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
from app.models.domain import (
    AdjustmentsData,
    Form1099INTData,
    Form1099NECData,
    Form1099SSAData,
    TaxReturnInput,
    W2Data,
)
from tests.test_historical_federal import YEARS, make, values
from tests.test_posted_form_echo import _post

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


# ── Worksheet 2 line 5: each spouse's own compensation limit ─


# Joint; filer 67, covered, wages 4,500, benefits 30,000, interest 40,000, pays
# 7,000; spouse 66, wages 3,000, not covered. Worksheet 1: line 1 47,500; line 6
# 62,500; line 8 30,500; line 10 18,500; line 13 6,000; line 14 15,725; line 17
# 21,725; line 19 69,225, under the joint range in every year. Worksheet 2
# line 5: the filer is the higher-paid spouse, so 4,500. Worksheet 3: line 3
# 43,000; line 8 58,000; line 10 26,000; line 12 14,000; line 16 11,900;
# line 19 17,900. 2024 tax: 60,900 - 32,300 = 28,600; 2,320 + 12% x 5,425.
@pytest.mark.parametrize("year", YEARS)
def test_higher_paid_spouse_is_limited_to_own_compensation(year: int) -> None:
    filer = _person(4500, 30000, covered_by_retirement_plan=True, is_65_or_older=True)
    filer["form_1099_ints"] = [Form1099INTData(interest_income=Decimal("40000"))]
    got = values(
        make(
            year,
            "mfj",
            primary=filer,
            spouse=_person(3000, 0, covered_by_retirement_plan=False, is_65_or_older=True),
            adjustments=_ira(7000),
        )
    )
    assert got["adjustments.ira_magi"] == 69225
    assert got["adjustments.ira_primary_lower"] == 0
    assert got["adjustments.ira_primary_line5"] == 4500
    assert got["adjustments.ira_primary"] == 4500
    assert got["adjustments.ira"] == 4500
    assert got["gross_income.social_security"] == 17900
    assert got["agi.total"] == 60900
    if year == 2024:
        assert got["taxable_income"] == 28600
        assert got["tax.brackets"] == 2971


# 2024 joint, both 60; filer covered, wages 9,000, interest 150,000, benefits
# 24,000, pays 8,000; spouse without pay, not covered, pays 8,000. Worksheet 1:
# line 1 159,000; line 6 171,000; line 8 139,000; line 10 127,000; line 13
# 6,000; line 14 107,950; line 17 20,400 (85% of benefits); line 19 179,400.
# Filer: at or over $143,000, nothing. Spouse: under $230,000, so 8,000 by
# income, but line 5 is 0 + 9,000 - 8,000 = 1,000. Worksheet 3 line 19 20,400.
def test_lower_paid_spouse_adds_the_others_pay_less_the_others_contributions() -> None:
    filer = _person(9000, 24000, covered_by_retirement_plan=True, age_at_year_end=60)
    filer["form_1099_ints"] = [Form1099INTData(interest_income=Decimal("150000"))]
    spouse: dict[str, object] = {"covered_by_retirement_plan": False, "age_at_year_end": 60}
    got = values(make(2024, "mfj", primary=filer, spouse=spouse, adjustments=_ira(8000, 8000)))
    assert got["adjustments.ira_magi"] == 179400
    assert got["adjustments.ira_primary"] == 0
    assert got["adjustments.ira_spouse_lower"] == 1
    assert got["adjustments.ira_spouse_line5"] == 1000
    assert got["adjustments.ira_spouse"] == 1000
    assert got["adjustments.ira"] == 1000
    assert got["gross_income.social_security"] == 20400
    assert got["agi.total"] == 178400


# The limit is general law (IRC 219(c); Pub. 590-A Worksheet 1-2 line 5), not
# only Appendix B: joint returns without a plan or benefits, everyone aged 40.
#   5,000 / 5,000 paying 7,000 / 1,000: equal pay, so each is limited to their own.
#   10,000 / 0 paying 7,000 / 7,000: the spouse has 0 + 10,000 - 7,000 = 3,000.
#   10,000 / 0 paying 0 / 7,000: nothing to subtract, the full limit.
#   100,000 / 0 paying 7,000 / 7,000: 93,000 is left, both in full.
#   3,000 / 20,000 paying 7,000 / 2,000: the filer has 3,000 + 20,000 - 2,000.
#   3,000 / 9,000 paying 7,000 / 7,000: the filer has 3,000 + 9,000 - 7,000 = 5,000.
@pytest.mark.parametrize(
    ("pay", "paid", "deducted"),
    [
        ((5000, 5000), (7000, 1000), (5000, 1000)),
        ((10000, 0), (7000, 7000), (7000, 3000)),
        ((10000, 0), (0, 7000), (0, 7000)),
        ((100000, 0), (7000, 7000), (7000, 7000)),
        ((3000, 20000), (7000, 2000), (7000, 2000)),
        ((3000, 9000), (7000, 7000), (5000, 7000)),
    ],
)
def test_compensation_limit_per_spouse_without_a_plan_or_benefits(
    pay: tuple[int, int], paid: tuple[int, int], deducted: tuple[int, int]
) -> None:
    got = values(
        make(
            2024,
            "mfj",
            primary=_person(pay[0], 0),
            spouse=_person(pay[1], 0) if pay[1] else {},
            adjustments=_ira(*paid),
        )
    )
    assert got["adjustments.ira_primary"] == deducted[0]
    assert got["adjustments.ira_spouse"] == deducted[1]
    assert got["adjustments.ira"] == sum(deducted)
    assert got["agi.total"] == sum(pay) - sum(deducted)


# The other spouse's contributions count up to that spouse's own limit only
# (IRC 219(c)(1)(B)(ii): the deduction and designated nondeductible amount).
# 2023: the limit is 6,500, or 7,500 from age 50. Wages 9,000 / 0, both pay 7,500.
@pytest.mark.parametrize(("age", "own", "spouse"), [(40, 6500, 2500), (55, 7500, 1500)])
def test_other_spouses_contributions_count_up_to_their_limit(
    age: int, own: int, spouse: int
) -> None:
    got = values(
        make(
            2023,
            "mfj",
            primary=_person(9000, 0, age_at_year_end=age),
            spouse={"age_at_year_end": 55},
            adjustments=_ira(7500, 7500),
        )
    )
    assert got["adjustments.ira_primary"] == own
    assert got["adjustments.ira_spouse_line5"] == spouse
    assert got["adjustments.ira_spouse"] == spouse


# One person's return: pay of 3,000 limits a 7,000 contribution in every status
# that is not joint, as before. Nontaxable combat pay is compensation of the
# person paid it (IRC 219(f)(7)): on a joint return 2,000 of wages and 4,000 of
# combat pay support 6,000, and the spouse without pay has 6,000 - 6,000 left.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("status", ["single", "hoh", "mfs", "qss"])
def test_one_person_is_limited_to_own_pay(year: int, status: str) -> None:
    got = values(
        make(
            year,
            status,
            primary=_person(3000, 0),
            adjustments=_ira(7000),
            other_dependents=1 if status in ("hoh", "qss") else 0,
        )
    )
    assert got["adjustments.ira_primary_line5"] == 3000
    assert got["adjustments.ira"] == 3000


def test_combat_pay_counts_for_the_person_paid_it() -> None:
    soldier = _person(2000, 0, nontaxable_combat_pay=Decimal("4000"))
    got = values(make(2024, "mfj", primary=soldier, adjustments=_ira(7000, 7000)))
    assert got["adjustments.ira_primary_comp"] == 6000
    assert got["adjustments.ira_primary"] == 6000
    assert got["adjustments.ira_spouse"] == 0
    assert got["adjustments.ira"] == 6000


# A blank age is asked for only where the age could change a deduction. Pay of
# 3,000 holds a 7,000 contribution to 3,000 at any age (the interest only bars
# the earned income credit, which asks for the age itself). But the filer of
# the 179,400 example above with a blank age may have a limit of 7,000 or
# 8,000, and the spouse's line 5 is 9,000 less that: 2,000 or 1,000.
def test_blank_age_is_asked_only_where_it_matters() -> None:
    low = _person(3000, 0, age_at_year_end=None)
    low["form_1099_ints"] = [Form1099INTData(interest_income=Decimal("20000"))]
    got = values(make(2024, primary=low, adjustments=_ira(7000)))
    assert got["adjustments.ira"] == 3000

    def joint(paid: int) -> dict[str, Decimal]:
        filer = _person(9000, 24000, covered_by_retirement_plan=True, age_at_year_end=None)
        filer["form_1099_ints"] = [Form1099INTData(interest_income=Decimal("150000"))]
        return values(
            make(2024, "mfj", primary=filer, spouse={"age_at_year_end": 60},
                 adjustments=_ira(paid, 8000))
        )

    # 7,000 is within the limit at any age: line 5 is 9,000 - 7,000.
    assert joint(7000)["adjustments.ira_spouse"] == 2000
    with pytest.raises(UnsupportedScenarioError, match="enter the age"):
        joint(8000)


# The age matters whenever it changes what either spouse deducts, also when the
# total stays the same: wages 9,000 / 0, both pay 8,000, nobody covered. Under
# 50 the filer deducts 7,000 and the spouse 9,000 - 7,000 = 2,000; from 50 it
# is 8,000 and 1,000.
def test_blank_age_is_asked_when_it_moves_the_deduction_between_spouses() -> None:
    def joint(age: int | None) -> dict[str, Decimal]:
        return values(
            make(2024, "mfj", primary=_person(9000, 0, age_at_year_end=age),
                 spouse={"age_at_year_end": 60}, adjustments=_ira(8000, 8000))
        )

    assert [joint(49)[k] for k in ("adjustments.ira_primary", "adjustments.ira_spouse")] == [
        7000, 2000]
    assert [joint(50)[k] for k in ("adjustments.ira_primary", "adjustments.ira_spouse")] == [
        8000, 1000]
    with pytest.raises(UnsupportedScenarioError, match="enter the age"):
        joint(None)


# 2022 joint, both covered. Filer: age blank, wages 2,432, interest 126,567,
# pays 6,999; spouse 64, no pay, pays 5,999; educator expenses 258. Modified AGI
# 128,741 is 259 under the 129,000 ceiling: 259 / 20,000 of 6,000 is 77.70 and
# of 7,000 is 90.65, both rounded up to the next $10 and both under $200, so
# $200 at any age. The spouse's line 5 is 0 + 2,432 - 2,432 = 0.
def test_blank_age_is_not_asked_at_the_200_dollar_floor() -> None:
    def joint(age: int | None) -> dict[str, Decimal]:
        filer = _person(2432, 0, covered_by_retirement_plan=True, age_at_year_end=age)
        filer["form_1099_ints"] = [Form1099INTData(interest_income=Decimal("126567"))]
        spouse: dict[str, object] = {"covered_by_retirement_plan": True, "age_at_year_end": 64}
        adjustments = _ira(6999, 5999)
        adjustments.educator_expenses = Decimal("258")
        return values(make(2022, "mfj", primary=filer, spouse=spouse, adjustments=adjustments))

    for age in (49, 50, None):
        got = joint(age)
        assert got["adjustments.ira_magi"] == 128741
        assert got["adjustments.ira_primary"] == 200
        assert got["adjustments.ira_spouse"] == 0
        assert got["adjustments.ira"] == 200
        assert got["agi.total"] == 128541


# Without a way to figure the return again at age 50 the blank age cannot be
# shown to be harmless, so it is asked for.
def test_blank_age_is_asked_when_the_other_age_cannot_be_checked() -> None:
    inputs = make(2024, primary=_person(3000, 0, age_at_year_end=None), adjustments=_ira(7000))
    resolved = {"fed.2024.adjustments.ira": Decimal("3000")}
    with pytest.raises(UnsupportedScenarioError, match="enter the age"):
        check_computed_scenario(inputs, 2024, resolved)
    check_computed_scenario(inputs, 2024, resolved, lambda fixed: resolved)
    # No contribution, no deduction for an age to change.
    inputs.adjustments = _ira(0)
    check_computed_scenario(inputs, 2024, resolved)


# A joint return entered with one person leaves the other's age unknown, as it
# does for the earned income credit without a child. 2024, filer 40, wages
# 100,000, nobody covered, no record for the spouse, who pays 8,000: 7,000 is
# deductible under 50 and 8,000 from 50, so the age is asked for.
def _joint_without_a_spouse_record(own: int, spouse: int) -> dict[str, Decimal]:
    both = make(
        2024,
        "mfj",
        primary=_person(100000, 0, covered_by_retirement_plan=False),
        adjustments=_ira(own, spouse),
    )
    return values(both.model_copy(update={"taxpayers": both.taxpayers[:1]}))


def test_a_missing_spouse_record_is_a_blank_age() -> None:
    with pytest.raises(UnsupportedScenarioError, match="enter the age") as refusal:
        _joint_without_a_spouse_record(0, 8000)
    assert "no spouse entered" in str(refusal.value)
    # Entered with an age, either answer computes.
    for age, deduction in ((49, 7000), (50, 8000)):
        got = values(
            make(
                2024,
                "mfj",
                primary=_person(100000, 0, covered_by_retirement_plan=False),
                spouse={"age_at_year_end": age},
                adjustments=_ira(0, 8000),
            )
        )
        assert got["adjustments.ira_spouse"] == deduction


# Asked only where that age can change a deduction: 7,000 is within the limit
# at any age, and the filer's own contribution does not depend on it (the
# filer is not the lower-paid spouse, so line 5 is the filer's own pay).
def test_a_missing_spouse_record_is_not_asked_about_where_it_cannot_matter() -> None:
    assert _joint_without_a_spouse_record(0, 7000)["adjustments.ira"] == 7000
    assert _joint_without_a_spouse_record(7000, 0)["adjustments.ira"] == 7000
    assert _joint_without_a_spouse_record(0, 0)["adjustments.ira"] == 0


# The person who is not entered is named only where their age decides
# something. 2024, wages 100,000, nobody covered, the age of the person
# entered blank: an own contribution of 8,000 is 7,000 under 50 and 8,000 from
# 50, so that age is asked for. The other spouse's age matters only beside a
# contribution of their own over 7,000; the one-earner comparison of the
# what-if page has no field for such a contribution and no place to add that
# spouse.
def _blank_age_alone(own: int, spouse: int, record: str = "primary") -> TaxReturnInput:
    earner = _person(100000, 0, covered_by_retirement_plan=False, age_at_year_end=None)
    first, second = (earner, {}) if record == "primary" else ({}, earner)
    both = make(2024, "mfj", primary=first, spouse=second, adjustments=_ira(own, spouse))
    return both.model_copy(
        update={"taxpayers": [tp for tp in both.taxpayers if tp.role == record]}
    )


@pytest.mark.parametrize(
    ("own", "spouse", "record"),
    [(8000, 0, "primary"), (8000, 7000, "primary"), (0, 8000, "spouse"), (7000, 8000, "spouse")],
)
def test_a_blank_own_age_is_asked_without_naming_the_missing_spouse(
    own: int, spouse: int, record: str
) -> None:
    with pytest.raises(UnsupportedScenarioError) as refusal:
        values(_blank_age_alone(own, spouse, record))
    assert str(refusal.value) == "The IRA limit is higher from age 50: enter the age at year end"


@pytest.mark.parametrize(
    ("own", "spouse", "record", "who"),
    [
        (8000, 8000, "primary", "spouse"),
        (7000, 8000, "primary", "spouse"),
        (8000, 8000, "spouse", "second person"),
        (8000, 7000, "spouse", "second person"),
    ],
)
def test_the_missing_spouse_is_named_where_their_age_decides(
    own: int, spouse: int, record: str, who: str
) -> None:
    with pytest.raises(UnsupportedScenarioError) as refusal:
        values(_blank_age_alone(own, spouse, record))
    assert str(refusal.value) == (
        "The IRA limit is higher from age 50: enter the age at year end. This joint return "
        f"has no {who} entered: add that person with their age"
    )


# Without a way to figure the return again nobody's age can be shown to be
# harmless, so the person who is not entered is still named.
def test_the_missing_spouse_is_named_when_nothing_can_be_compared() -> None:
    resolved = {"fed.2024.adjustments.ira": Decimal("7000")}
    with pytest.raises(UnsupportedScenarioError, match="no spouse entered"):
        check_computed_scenario(_blank_age_alone(8000, 0), 2024, resolved)


# The what-if page with the Spouse section blank: the age of the spouse
# entered is enough, and the page could not take the other spouse anyway.
def test_the_what_if_page_asks_only_for_the_age_it_can_take() -> None:
    fields = {
        "scenario": "filing_status",
        "tax_year": "2024",
        "filing_status": "single",
        "community_allocated": "1",
        "p_first": "Ann",
        "p_last": "Tester",
        "p_student": "no",
        "p_w2_0_wages": "100000",
        "p_w2_0_federal_withheld": "12000",
        "adj_ira": "8000",
    }
    refused = _post("/whatif", fields)
    assert refused.status_code == 400
    notice = refused.text.split('class="notice notice-error"')[1].split("</div>")[0]
    assert "The IRA limit is higher from age 50: enter the age at year end" in notice
    assert "no spouse entered" not in notice
    assert "add that person" not in notice
    for age in ("49", "50"):
        assert _post("/whatif", {**fields, "p_age": age}).status_code == 200


# ── Negative contributions ──────────────────────────────────
#
# Only the engine accepts a negative contribution; the pages reject it. It
# counts as none for the person who entered it and takes nothing from the
# other spouse. 2024 joint, both 40, wages 100,000, nobody covered.
@pytest.mark.parametrize(("own", "spouse"), [(-2000, 7000), (7000, -2000)])
@pytest.mark.parametrize("year", YEARS)
def test_a_negative_contribution_does_not_cut_the_other_spouses_deduction(
    year: int, own: int, spouse: int
) -> None:
    got = values(
        make(
            year,
            "mfj",
            primary=_person(100000, 0, covered_by_retirement_plan=False),
            spouse={"covered_by_retirement_plan": False},
            adjustments=_ira(own, spouse),
        )
    )
    limit = min(7000, LIMIT[year])
    assert got["adjustments.ira_primary"] == (limit if own > 0 else 0)
    assert got["adjustments.ira_spouse"] == (limit if spouse > 0 else 0)
    assert got["adjustments.ira"] == limit
    assert got["agi.total"] == 100000 - limit


@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("status", ["single", "mfs"])
def test_a_negative_contribution_is_no_contribution(year: int, status: str) -> None:
    got = values(make(year, status, 100000, adjustments=_ira(-2000)))
    assert got["adjustments.ira_primary"] == 0
    assert got["adjustments.ira"] == 0
    assert got["agi.total"] == 100000
    # A negative amount in the spouse field of a return that is not joint is
    # not refused (only a positive one is) and no longer cuts the filer's own.
    got = values(
        make(
            year,
            status,
            primary=_person(100000, 0, covered_by_retirement_plan=False),
            adjustments=_ira(5000, -500),
        )
    )
    assert got["adjustments.ira_spouse"] == 0
    assert got["adjustments.ira"] == 5000


# A negative amount for one spouse must not hide the other's contribution from
# the age question: the packs floor each person's amount at zero, so -9,000
# and 8,000 deduct 7,000 under 50 and 8,000 from 50 (2024, wages 100,000,
# nobody covered), whatever the two add up to.
@pytest.mark.parametrize("known_age", [49, 50])
def test_a_negative_contribution_does_not_hide_a_blank_age(known_age: int) -> None:
    def joint(spouse: dict[str, object], own: int = -9000, theirs: int = 8000) -> TaxReturnInput:
        return make(
            2024,
            "mfj",
            primary=_person(100000, 0, covered_by_retirement_plan=False),
            spouse={"covered_by_retirement_plan": False, **spouse},
            adjustments=_ira(own, theirs),
        )

    with pytest.raises(UnsupportedScenarioError, match="enter the age"):
        values(joint({"age_at_year_end": None}))
    without_record = joint({})
    with pytest.raises(UnsupportedScenarioError, match="enter the age") as refusal:
        values(without_record.model_copy(update={"taxpayers": without_record.taxpayers[:1]}))
    assert "no spouse entered" in str(refusal.value)

    deduction = 8000 if known_age >= 50 else 7000
    got = values(joint({"age_at_year_end": known_age}))
    assert got["adjustments.ira_primary"] == 0
    assert got["adjustments.ira_spouse"] == deduction
    assert got["adjustments.ira"] == deduction
    assert got["agi.total"] == 100000 - deduction

    # The same with the spouses the other way round: the filer's age is blank.
    swapped = make(
        2024,
        "mfj",
        primary={"covered_by_retirement_plan": False, "age_at_year_end": None},
        spouse=_person(100000, 0, covered_by_retirement_plan=False),
        adjustments=_ira(8000, -9000),
    )
    with pytest.raises(UnsupportedScenarioError, match="enter the age"):
        values(swapped)
    # Two negative amounts leave no deduction for an age to change.
    assert values(joint({"age_at_year_end": None}, -9000, -8000))["adjustments.ira"] == 0


# Line 5 of the lower-paid spouse subtracts the other spouse's contributions.
# A negative amount there was added instead: with no pay, a 7,000 contribution
# and a spouse with wages of 1,047.05 and -6,000, line 5 was 7,047.05 and the
# filer's own amount 7,000 (the total was still held to 1,047.05, with cents).
# Counted as none, line 5 is the spouse's 1,047.05 and the deduction 1,047.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("negative", [-6000, -1])
def test_a_negative_contribution_does_not_raise_the_other_spouses_limit(
    year: int, negative: int
) -> None:
    def joint(theirs: int) -> dict[str, Decimal]:
        return values(
            make(
                year,
                "mfj",
                primary={"covered_by_retirement_plan": False},
                spouse={
                    "w2s": [W2Data(wages=Decimal("1047.05"))],
                    "covered_by_retirement_plan": False,
                },
                adjustments=_ira(7000, theirs),
            )
        )

    got = joint(negative)
    assert got["adjustments.ira_primary_line5"] == Decimal("1047.05")
    assert got["adjustments.ira_primary"] == 1047
    assert got["adjustments.ira_spouse"] == 0
    assert got["adjustments.ira"] == 1047
    assert got["agi.total"] == Decimal("0.05")

    # The other way round, for the spouse's line 5.
    mirrored = values(
        make(
            year,
            "mfj",
            primary=_person(0, 0, covered_by_retirement_plan=False)
            | {"w2s": [W2Data(wages=Decimal("1047.05"))]},
            spouse={"covered_by_retirement_plan": False},
            adjustments=_ira(negative, 7000),
        )
    )
    assert mirrored["adjustments.ira_spouse_line5"] == Decimal("1047.05")
    assert mirrored["adjustments.ira_spouse"] == 1047
    assert mirrored["adjustments.ira"] == 1047


# "Counts as none" for every rule and for the age question: a return with a
# negative contribution is the return with 0 in its place. Only the two echoed
# inputs differ. The second couple was asked for the filer's age in 2021 and
# 2022, because the spouse's -1,000 made line 5 6,500 (6,000 under 50, 6,500
# from 50); at 5,500 the age changes nothing.
_ECHOED_CONTRIBUTIONS = ("input.adjustments.ira_contributions", "input.ira.spouse_contributions")


def _without_the_echo(inputs: TaxReturnInput) -> dict[str, Decimal]:
    return {k: v for k, v in values(inputs).items() if k not in _ECHOED_CONTRIBUTIONS}


@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize(
    ("status", "primary", "spouse", "own", "theirs"),
    [
        ("mfj", _person(0, 0), _person(1047, 0), 7000, -6000),
        ("mfj", _person(0, 0, age_at_year_end=None), _person(5500, 0), 8000, -1000),
        ("mfj", _person(9000, 24000, covered_by_retirement_plan=True), _person(3000, 0), -500, 8000),
        ("mfj", _person(120000, 0, covered_by_retirement_plan=True), _person(4000, 0), -7000, 6000),
        ("mfj", _person(2000, 0), _person(0, 0), -3000, -4000),
        ("single", _person(50000, 0, covered_by_retirement_plan=True), None, -2500, 0),
        ("hoh", _person(3000, 0), None, -1, 0),
        ("mfs", _person(4000, 8000, covered_by_retirement_plan=True), None, -4000, 0),
    ],
)
def test_a_negative_contribution_is_the_same_return_as_none(
    year: int,
    status: str,
    primary: dict[str, object],
    spouse: dict[str, object] | None,
    own: int,
    theirs: int,
) -> None:
    def figured(adjustments: AdjustmentsData) -> dict[str, Decimal]:
        return _without_the_echo(
            make(year, status, primary=primary, spouse=spouse, adjustments=adjustments)
        )

    assert figured(_ira(own, theirs)) == figured(_ira(max(own, 0), max(theirs, 0)))


# ── Self-employment losses ──────────────────────────────────
#
# Pub. 590-A, What Is Compensation: "If you have a net loss from
# self-employment, don't subtract the loss from your salaries or wages when
# figuring your total compensation." A negative 1099-NEC total can only be
# entered through the engine; the pages and the CSV import reject it.


def _loss(amount: int) -> list[Form1099NECData]:
    return [Form1099NECData(nonemployee_compensation=Decimal(-amount))]


# 2024 joint, both 40, nobody covered. Filer: wages 60,000, 1099-NEC -55,000,
# interest 40,000, pays 7,000. Spouse: wages 4,000. The filer's compensation is
# the 60,000 of wages, so 7,000 is deductible. AGI 60,000 + 4,000 + 40,000 -
# 55,000 - 7,000 = 42,000; taxable 12,800; Tax Table 1,283.
def test_joint_loss_is_not_subtracted_from_that_spouses_wages() -> None:
    filer = _person(60000, 0, covered_by_retirement_plan=False, form_1099_necs=_loss(55000))
    filer["form_1099_ints"] = [Form1099INTData(interest_income=Decimal("40000"))]
    spouse = _person(4000, 0, covered_by_retirement_plan=False)
    got = values(make(2024, "mfj", primary=filer, spouse=spouse, adjustments=_ira(7000)))
    assert got["adjustments.ira_primary_comp"] == 60000
    assert got["adjustments.ira_primary_line5"] == 60000
    assert got["adjustments.ira_compensation"] == 64000
    assert got["adjustments.ira"] == 7000
    assert got["agi.total"] == 42000
    assert got["taxable_income"] == 12800
    assert got["tax.brackets"] == 1283


# 2024 joint. Filer: wages 1,000, pays 500. Spouse: wages 10,059, 1099-NEC
# -5,129, pays 5,430. Interest 60,000. The spouse's compensation is 10,059, so
# both deduct in full: 5,930. AGI 1,000 + 10,059 - 5,129 + 60,000 - 5,930.
def test_joint_loss_of_the_spouse_who_contributes() -> None:
    filer = _person(1000, 0, covered_by_retirement_plan=False)
    filer["form_1099_ints"] = [Form1099INTData(interest_income=Decimal("60000"))]
    spouse = _person(10059, 0, covered_by_retirement_plan=False, form_1099_necs=_loss(5129))
    got = values(make(2024, "mfj", primary=filer, spouse=spouse, adjustments=_ira(500, 5430)))
    assert got["adjustments.ira_spouse_comp"] == 10059
    assert got["adjustments.ira_primary"] == 500
    assert got["adjustments.ira_spouse"] == 5430
    assert got["adjustments.ira"] == 5930
    assert got["agi.total"] == 60000


# One spouse's loss does not reduce the other's compensation either: filer
# 1099-NEC 20,000 (Schedule SE: 18,470 x 15.3% = 2,826, half 1,413), spouse
# 1099-NEC -25,000, both pay 7,000. The filer has 20,000 - 1,413 = 18,587 and
# the spouse 0 + 18,587 less the filer's contribution up to the year's limit.
@pytest.mark.parametrize("year", YEARS)
def test_a_loss_is_floored_per_person_not_for_the_couple(year: int) -> None:
    filer: dict[str, object] = {
        "covered_by_retirement_plan": False,
        "form_1099_necs": [Form1099NECData(nonemployee_compensation=Decimal("20000"))],
        "form_1099_ints": [Form1099INTData(interest_income=Decimal("50000"))],
    }
    spouse: dict[str, object] = {
        "covered_by_retirement_plan": False, "form_1099_necs": _loss(25000)
    }
    got = values(make(year, "mfj", primary=filer, spouse=spouse, adjustments=_ira(7000, 7000)))
    limit = min(7000, LIMIT[year])
    assert got["adjustments.ira_primary_comp"] == 18587
    assert got["adjustments.ira_spouse_comp"] == 0
    assert got["adjustments.ira_compensation"] == 18587
    assert got["adjustments.ira_spouse_line5"] == 18587 - limit
    assert got["adjustments.ira"] == 2 * limit


# The 60,000 / -55,000 return above in every year: the year's limit is
# deductible, and the couple's compensation is the 64,000 of wages.
@pytest.mark.parametrize("year", YEARS)
def test_joint_loss_leaves_the_years_limit_deductible(year: int) -> None:
    filer = _person(60000, 0, covered_by_retirement_plan=False, form_1099_necs=_loss(55000))
    filer["form_1099_ints"] = [Form1099INTData(interest_income=Decimal("40000"))]
    spouse = _person(4000, 0, covered_by_retirement_plan=False)
    got = values(make(year, "mfj", primary=filer, spouse=spouse, adjustments=_ira(7000)))
    limit = min(7000, LIMIT[year])
    assert got["adjustments.ira_primary_comp"] == 60000
    assert got["adjustments.ira_compensation"] == 64000
    assert got["adjustments.ira"] == limit
    assert got["agi.total"] == 49000 - limit


# Single, age 40, 1099-NEC -5,000, interest 30,000, no contribution: Schedule 1
# line 20 is 0, never negative. AGI 25,000; 2024: taxable 10,400, Tax Table 1,043.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("status", ["single", "mfs"])
def test_a_loss_without_wages_gives_no_negative_deduction(year: int, status: str) -> None:
    filer: dict[str, object] = {
        "form_1099_necs": _loss(5000),
        "form_1099_ints": [Form1099INTData(interest_income=Decimal("30000"))],
    }
    got = values(make(year, status, primary=filer))
    assert got["adjustments.ira_compensation"] == 0
    assert got["adjustments.ira"] == 0
    assert got["adjustments.total"] == 0
    assert got["agi.total"] == 25000
    if year == 2024:
        assert got["taxable_income"] == 10400
        assert got["tax.brackets"] == 1043


# The same filer paying 7,000 has no compensation and deducts nothing.
@pytest.mark.parametrize("year", YEARS)
def test_a_loss_without_wages_supports_no_contribution(year: int) -> None:
    filer: dict[str, object] = {
        "form_1099_necs": _loss(5000),
        "form_1099_ints": [Form1099INTData(interest_income=Decimal("30000"))],
    }
    got = values(make(year, primary=filer, adjustments=_ira(7000)))
    assert got["adjustments.ira"] == 0
    assert got["agi.total"] == 25000


# Single, wages 10,000, 1099-NEC -4,000, interest 30,000, pays 7,000: the wages
# are the compensation, so the year's limit is deductible.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("status", ["single", "hoh", "mfs", "qss"])
def test_single_loss_is_not_subtracted_from_wages(year: int, status: str) -> None:
    filer = _person(10000, 0, covered_by_retirement_plan=False, form_1099_necs=_loss(4000))
    filer["form_1099_ints"] = [Form1099INTData(interest_income=Decimal("30000"))]
    got = values(
        make(
            year,
            status,
            primary=filer,
            adjustments=_ira(7000),
            other_dependents=1 if status in ("hoh", "qss") else 0,
        )
    )
    assert got["adjustments.ira_compensation"] == 10000
    assert got["adjustments.ira"] == min(7000, LIMIT[year])
    assert got["agi.total"] == 36000 - min(7000, LIMIT[year])


# ── Cents on a return that is not joint ─────────────────────
#
# As before the per-spouse limit: a deduction held down by compensation is the
# compensation to the cent, and the person's own amount is figured before that
# limit. Single, 40, one W-2 of 3,000.40, interest 30,000, pays 7,000.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("status", ["single", "hoh", "mfs", "qss"])
def test_compensation_limit_keeps_cents_when_not_joint(year: int, status: str) -> None:
    filer: dict[str, object] = {
        "w2s": [W2Data(wages=Decimal("3000.40"))],
        "covered_by_retirement_plan": False,
        "form_1099_ints": [Form1099INTData(interest_income=Decimal("30000"))],
    }
    got = values(
        make(
            year,
            status,
            primary=filer,
            adjustments=_ira(7000),
            other_dependents=1 if status in ("hoh", "qss") else 0,
        )
    )
    assert got["adjustments.ira_primary"] == min(7000, LIMIT[year])
    assert got["adjustments.ira_primary_line5"] == Decimal("3000.40")
    assert got["adjustments.ira"] == Decimal("3000.40")
    assert str(got["adjustments.ira"]) == "3000.40"
    assert got["agi.total"] == 30000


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
