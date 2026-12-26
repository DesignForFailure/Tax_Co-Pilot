# SPDX-License-Identifier: AGPL-3.0-or-later
"""IRA deduction for Social Security recipients (Pub. 590-A Appendix B).

Worksheet 1 adds to modified AGI the benefits that would be taxable with no IRA
deduction, Worksheet 2 phases the deduction out on that figure, and Worksheet 3
taxes the benefits with the deduction taken. Every expected number is worked
line by line from those worksheets. All people and amounts are made up.
"""

from decimal import Decimal
from pathlib import Path

import pytest

from app.engine.scenario_checks import UnsupportedScenarioError, check_computed_scenario
from app.models.domain import AdjustmentsData, Form1099INTData, Form1099SSAData, W2Data
from tests.test_historical_federal import YEARS, make, values

LIMIT = {2021: 6000, 2022: 6000, 2023: 6500, 2024: 7000, 2025: 7000}


def _person(wages: int, benefits: int, **extra: object) -> dict[str, object]:
    person: dict[str, object] = {"w2s": [W2Data(wages=Decimal(wages))], **extra}
    if benefits:
        person["form_1099_ssas"] = [Form1099SSAData(total_benefits=Decimal(benefits))]
    return person


def _ira(own: int, spouse: int = 0) -> AdjustmentsData:
    return AdjustmentsData(
        ira_contributions=Decimal(own), spouse_ira_contributions=Decimal(spouse)
    )


# Issue #103. Worksheet 1: line 1 4,000; line 3 4,000; line 6 8,000; line 7 $0
# (box C); line 14 6,800; line 16 6,800; line 17 6,800; line 19 10,800.
# Worksheet 2: 10,800 is not under $10,000, so nothing is deductible.
# Worksheet 3: line 8 8,000; line 16 6,800; line 19 6,800.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("covered", ["filer", "spouse"])
def test_separate_return_with_benefits_and_a_covered_spouse(year: int, covered: str) -> None:
    got = values(
        make(
            year,
            "mfs",
            primary=_person(4000, 8000, covered_by_retirement_plan=covered == "filer"),
            spouse_covered_by_retirement_plan=covered == "spouse",
            adjustments=_ira(4000),
        )
    )
    assert got["adjustments.ira_agi_before_ss"] == 4000
    assert got["adjustments.ira_ss_provisional"] == 8000
    assert got["adjustments.ira_ss_lower"] == 0
    assert got["adjustments.ira_ss_upper"] == 6800
    assert got["adjustments.ira_ss_taxable"] == 6800
    assert got["adjustments.ira_magi"] == 10800
    assert got["adjustments.ira"] == 0
    assert got["gross_income.social_security"] == 6800
    assert got["agi.total"] == 10800


# Wages 4,000, benefits 2,000. Worksheet 1: line 6 5,000; line 14 4,250;
# line 16 1,700; line 19 5,700. Worksheet 2: line 3 4,300, times 60%, 65% or 70%
# (rounded up to $10). Worksheet 3: line 8 is 4,000 less the deduction plus 1,000.
@pytest.mark.parametrize(
    ("year", "deduction", "taxable", "agi"),
    [
        (2021, "2580", "1700", "3120"),
        (2022, "2580", "1700", "3120"),
        (2023, "2800", "1700", "2900"),
        (2024, "3010", "1691.50", "2681.50"),
        (2025, "3010", "1691.50", "2681.50"),
    ],
)
def test_separate_return_partial_deduction(
    year: int, deduction: str, taxable: str, agi: str
) -> None:
    got = values(
        make(
            year,
            "mfs",
            primary=_person(4000, 2000),
            spouse_covered_by_retirement_plan=True,
            adjustments=_ira(4000),
        )
    )
    assert got["adjustments.ira_ss_taxable"] == 1700
    assert got["adjustments.ira_magi"] == 5700
    assert got["adjustments.ira"] == Decimal(deduction)
    assert got["gross_income.social_security"] == Decimal(taxable)
    assert got["agi.total"] == Decimal(agi)


# Wages 9,000, benefits 1,000: modified AGI 9,000 + 850 = 9,850; line 3 is 150,
# and any percentage of it is under $200, so $200.
@pytest.mark.parametrize("year", YEARS)
def test_two_hundred_dollar_floor(year: int) -> None:
    got = values(
        make(
            year,
            "mfs",
            primary=_person(9000, 1000),
            spouse_covered_by_retirement_plan=True,
            adjustments=_ira(4000),
        )
    )
    assert got["adjustments.ira_magi"] == 9850
    assert got["adjustments.ira"] == 200
    assert got["gross_income.social_security"] == 850
    assert got["agi.total"] == 9650


# Appendix B "Comprehensive Example": joint return, age 65, covered, $12,000 of
# benefits. Worksheet 1 line 19 and Worksheet 3 line 19 are the printed figures.
# The 2023 deduction is 37.5% of 17,800 (Form 1040 instructions and IRC
# 219(g)(2)), $6,680; the publication's 2023 worksheet rounds the rate to 38%
# and prints $6,770.
@pytest.mark.parametrize(
    ("year", "wages", "paid", "magi", "deduction"),
    [
        (2021, 98700, 7000, 108900, 5640),
        (2022, 102700, 7000, 112900, 5640),
        (2023, 108000, 7500, 118200, 6680),
        (2024, 115000, 8000, 125200, 7120),
        (2025, 118000, 8000, 128200, 7120),
    ],
)
def test_publication_example(year: int, wages: int, paid: int, magi: int, deduction: int) -> None:
    got = values(
        make(
            year,
            "mfj",
            primary=_person(wages, 12000, covered_by_retirement_plan=True, age_at_year_end=65),
            adjustments=_ira(paid),
        )
    )
    assert got["adjustments.ira_ss_taxable"] == 10200
    assert got["adjustments.ira_magi"] == magi
    assert got["adjustments.ira"] == deduction
    assert got["gross_income.ss_provisional"] == wages - deduction + 6000
    assert got["gross_income.social_security"] == 10200
    assert got["agi.total"] == wages + 10200 - deduction


# Single (or separate and apart all year), covered, $20,000 of benefits. Worksheet 1:
# line 13 4,500; line 17 17,000, so modified AGI is wages plus 17,000, which is
# $5,000 below the top of the year's range: half the limit is deductible.
@pytest.mark.parametrize(
    ("year", "wages", "magi", "deduction"),
    [
        (2021, 54000, 71000, 3000),
        (2022, 56000, 73000, 3000),
        (2023, 61000, 78000, 3250),
        (2024, 65000, 82000, 3500),
        (2025, 67000, 84000, 3500),
    ],
)
@pytest.mark.parametrize("status", ["single", "mfs"])
def test_covered_filer_in_the_single_range(
    year: int, wages: int, magi: int, deduction: int, status: str
) -> None:
    got = values(
        make(
            year,
            status,
            primary=_person(wages, 20000, covered_by_retirement_plan=True),
            lived_apart_all_year=status == "mfs",
            adjustments=_ira(7000),
        )
    )
    assert got["adjustments.ira_ss_lower"] == 4500
    assert got["adjustments.ira_ss_taxable"] == 17000
    assert got["adjustments.ira_magi"] == magi
    assert got["adjustments.ira"] == deduction
    assert got["gross_income.social_security"] == 17000
    assert got["agi.total"] == wages + 17000 - deduction


# Joint return, only the spouse covered. Household wages are the top of the year's
# range for the spouse who is not covered, less 30,000; $30,000 of benefits add
# 25,500 (line 17), so modified AGI is 4,500 under the top: 4,500 times 60%, 65%
# (2,925, rounded up to 2,930) or 70%. The covered spouse is far over their range.
@pytest.mark.parametrize(
    ("year", "wages", "deduction"),
    [(2021, 178000, 2700), (2022, 184000, 2700), (2023, 198000, 2930), (2024, 210000, 3150),
     (2025, 216000, 3150)],
)
def test_joint_return_only_the_spouse_covered(year: int, wages: int, deduction: int) -> None:
    got = values(
        make(
            year,
            "mfj",
            primary=_person(wages - 10000, 30000, covered_by_retirement_plan=False),
            spouse=_person(10000, 0, covered_by_retirement_plan=True),
            adjustments=_ira(7000, 7000),
        )
    )
    assert got["adjustments.ira_ss_taxable"] == 25500
    assert got["adjustments.ira_magi"] == wages + 25500
    assert got["adjustments.ira_primary"] == deduction
    assert got["adjustments.ira_spouse"] == 0
    assert got["gross_income.social_security"] == 25500
    assert got["agi.total"] == wages + 25500 - deduction


# Head of household, covered, 2024: line 6 is 72,000 + 6,000 + 1,000 of
# tax-exempt interest; line 17 10,200; line 19 82,200; 4,800 times 70%.
def test_tax_exempt_interest_counts_in_worksheet_1() -> None:
    primary = _person(72000, 12000, covered_by_retirement_plan=True)
    primary["form_1099_ints"] = [Form1099INTData(tax_exempt_interest=Decimal("1000"))]
    got = values(make(2024, "hoh", primary=primary, other_dependents=1, adjustments=_ira(7000)))
    assert got["adjustments.ira_ss_provisional"] == 79000
    assert got["adjustments.ira_magi"] == 82200
    assert got["adjustments.ira"] == 3360
    assert got["gross_income.ss_provisional"] == 75640
    assert got["gross_income.social_security"] == 10200
    assert got["agi.total"] == 78840


# Qualifying surviving spouse, covered: the joint range of Worksheet 2 (30%,
# 32.5% in 2023, 35%) with the $25,000 and $9,000 amounts of box B. $20,000 of
# benefits add 17,000 (line 17), leaving modified AGI 16,000 under the top.
@pytest.mark.parametrize(
    ("year", "wages", "magi", "deduction"),
    [
        (2021, 92000, 109000, 4800),
        (2022, 96000, 113000, 4800),
        (2023, 103000, 120000, 5200),
        (2024, 110000, 127000, 5600),
        (2025, 113000, 130000, 5600),
    ],
)
def test_surviving_spouse_joint_range_with_the_single_base(
    year: int, wages: int, magi: int, deduction: int
) -> None:
    got = values(
        make(
            year,
            "qss",
            primary=_person(wages, 20000, covered_by_retirement_plan=True),
            adjustments=_ira(7000),
        )
    )
    assert got["adjustments.ira_ss_lower"] == 4500
    assert got["adjustments.ira_ss_taxable"] == 17000
    assert got["adjustments.ira_magi"] == magi
    assert got["adjustments.ira"] == deduction
    assert got["gross_income.social_security"] == 17000
    assert got["agi.total"] == wages + 17000 - deduction


# Age 55, single, covered: 5,000 under the top of the range, times 70% (2021,
# 2022), 75% (2023) or 80% (2024, 2025), the "all others" rate from age 50.
@pytest.mark.parametrize(
    ("year", "wages", "deduction"),
    [(2021, 54000, 3500), (2022, 56000, 3500), (2023, 61000, 3750), (2024, 65000, 4000),
     (2025, 67000, 4000)],
)
def test_age_50_rate_for_a_single_filer(year: int, wages: int, deduction: int) -> None:
    got = values(
        make(
            year,
            primary=_person(wages, 20000, covered_by_retirement_plan=True, age_at_year_end=55),
            adjustments=_ira(8000),
        )
    )
    assert got["adjustments.ira_magi"] == wages + 17000
    assert got["adjustments.ira"] == deduction
    assert got["agi.total"] == wages + 17000 - deduction


# Joint return, both covered, both contribute: each deduction is figured
# separately on the one modified AGI (Worksheet 2, Note). Worksheet 1 is the
# publication example's: 115,000 + 10,200 = 125,200, 17,800 under $143,000;
# times 35% for the filer (6,230) and 40% for the spouse aged 55 (7,120).
def test_joint_return_both_covered_figured_separately() -> None:
    got = values(
        make(
            2024,
            "mfj",
            primary=_person(105000, 12000, covered_by_retirement_plan=True),
            spouse=_person(10000, 0, covered_by_retirement_plan=True, age_at_year_end=55),
            adjustments=_ira(7000, 8000),
        )
    )
    assert got["adjustments.ira_magi"] == 125200
    assert got["adjustments.ira_primary"] == 6230
    assert got["adjustments.ira_spouse"] == 7120
    assert got["adjustments.ira"] == 13350
    assert got["gross_income.ss_provisional"] == 107650
    assert got["gross_income.social_security"] == 10200
    assert got["agi.total"] == 111850


# Benefits too small to be taxed: 20,000 + 4,000 is under $25,000, so Worksheet 1
# adds nothing and the covered filer is far below the range.
def test_untaxed_benefits_leave_modified_agi_alone() -> None:
    got = values(
        make(2024, primary=_person(20000, 8000, covered_by_retirement_plan=True),
             adjustments=_ira(5000))
    )
    assert got["adjustments.ira_ss_taxable"] == 0
    assert got["adjustments.ira_magi"] == 20000
    assert got["adjustments.ira"] == 5000
    assert got["agi.total"] == 15000


# Worksheets 1 and 3 start from the same line 1, which is AGI after Schedule 1
# lines 12 and 14. The single filer above with 3,000 more wages, 2,000 of moving
# expenses and 1,000 of reservist travel has the same line 1, so the same
# deduction. Worksheet 1 line 6 is line 1 plus 10,000; Worksheet 3 line 8 is
# that less the deduction (2021: 64,000 and 61,000).
@pytest.mark.parametrize(
    ("year", "wages", "deduction"),
    [(2021, 57000, 3000), (2022, 59000, 3000), (2023, 64000, 3250), (2024, 68000, 3500),
     (2025, 70000, 3500)],
)
def test_worksheets_1_and_3_share_line_1(year: int, wages: int, deduction: int) -> None:
    person = _person(
        wages,
        20000,
        covered_by_retirement_plan=True,
        active_duty_moving_expenses=Decimal("2000"),
        reservist_travel_expenses=Decimal("1000"),
    )
    got = values(make(year, primary=person, adjustments=_ira(7000)))
    assert got["adjustments.ira_agi_before_ss"] == wages - 3000
    assert got["adjustments.ira_ss_provisional"] == wages + 7000
    assert got["adjustments.ira_magi"] == wages + 14000
    assert got["adjustments.ira"] == deduction
    assert got["gross_income.ss_provisional"] == wages + 7000 - deduction
    assert got["gross_income.ss_provisional"] == (
        got["adjustments.ira_ss_provisional"] - got["adjustments.ira"]
    )
    assert got["gross_income.social_security"] == 17000
    assert got["agi.total"] == wages + 14000 - deduction


# ── Returns the fix must leave alone ────────────────────────


# Separate return, apart all year: the spouse's plan is ignored and the base
# amount is $25,000, so the deduction is full and no benefits are taxed.
@pytest.mark.parametrize("year", YEARS)
def test_living_apart_ignores_the_spouse_plan(year: int) -> None:
    got = values(
        make(
            year,
            "mfs",
            primary=_person(4000, 8000),
            spouse_covered_by_retirement_plan=True,
            lived_apart_all_year=True,
            adjustments=_ira(4000),
        )
    )
    assert got["adjustments.ira_magi"] == 4000
    assert got["adjustments.ira"] == 4000
    assert got["gross_income.social_security"] == 0
    assert got["agi.total"] == 0


# Nobody covered: the year's limit whatever the income, and benefits taxed after it.
@pytest.mark.parametrize("year", YEARS)
def test_nobody_covered_keeps_the_full_limit(year: int) -> None:
    got = values(make(year, primary=_person(90000, 20000), adjustments=_ira(7000)))
    assert got["adjustments.ira"] == LIMIT[year]
    assert got["gross_income.ss_provisional"] == 100000 - LIMIT[year]
    assert got["gross_income.social_security"] == 17000


# Without benefits Worksheet 1 adds nothing: wages 4,000 leave 6,000 of the
# $10,000 range, so 60% of the year's limit, and never more than was paid.
@pytest.mark.parametrize("year", YEARS)
def test_no_benefits_no_change(year: int) -> None:
    got = values(
        make(year, "mfs", primary=_person(4000, 0), spouse_covered_by_retirement_plan=True,
             adjustments=_ira(4000))
    )
    assert got["adjustments.ira_ss_taxable"] == 0
    assert got["adjustments.ira_magi"] == 4000
    assert got["adjustments.ira"] == min(4000, LIMIT[year] * 6 // 10)


# A pack that still leaves benefits out of modified AGI (a copy made before
# this fix) is refused, now also when only the spouse is covered.
@pytest.mark.parametrize("covered", ["filer", "spouse"])
def test_pack_without_worksheet_1_is_refused(covered: str) -> None:
    inputs = make(
        2024,
        "mfs",
        primary=_person(4000, 8000),
        spouse_covered_by_retirement_plan=True,
        adjustments=_ira(4000),
    )
    one, zero = Decimal("1"), Decimal("0")
    legacy = {
        "input.ira.primary_covered": one if covered == "filer" else zero,
        "input.ira.spouse_covered": one if covered == "spouse" else zero,
    }
    with pytest.raises(UnsupportedScenarioError, match="Appendix B"):
        check_computed_scenario(inputs, 2024, legacy)
    check_computed_scenario(inputs, 2024, {**legacy, "fed.2024.adjustments.ira_ss_taxable": zero})


# Such a pack is right for a separate filer who lived apart all year and whose
# spouse alone is covered (the spouse's plan does not count), so no refusal.
def test_pack_without_worksheet_1_still_computes_a_filer_living_apart() -> None:
    inputs = make(
        2024,
        "mfs",
        primary=_person(4000, 8000),
        spouse_covered_by_retirement_plan=True,
        lived_apart_all_year=True,
        adjustments=_ira(4000),
    )
    legacy = {
        "input.ira.primary_covered": Decimal("0"),
        "input.ira.spouse_covered": Decimal("1"),
        "input.flag.lived_apart": Decimal("1"),
    }
    check_computed_scenario(inputs, 2024, legacy)


def test_the_known_limit_is_gone() -> None:
    calculate = Path("app/templates/pages/calculate.html").read_text()
    roadmap = Path("ROADMAP.md").read_text().split("### M41")[1].split("## Phase")[0]
    assert "Appendix B" not in calculate
    assert "Appendix B" not in roadmap
