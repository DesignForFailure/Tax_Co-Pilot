# SPDX-License-Identifier: AGPL-3.0-or-later
"""Earned income after the deductible part of self-employment tax.

Form 1040 instructions, Standard Deduction Worksheet for Dependents, footnote:
"your earned income is the total of the amount(s) you reported on Form 1040 or
1040-SR, line 1z, and Schedule 1, lines 3, 6, 8r, 8t, and 8u minus the amount,
if any, on Schedule 1, line 15" (2021: line 1 and Schedule 1, lines 3 and 6).
Instructions for Form 2441, lines 4 and 5: "The amount shown on Schedule SE
(Form 1040), line 3, minus any deduction you claim on Schedule 1 (Form 1040),
line 15", figured for each spouse. All people and amounts are made up.
"""

from decimal import Decimal
from html import unescape
from pathlib import Path
from typing import TypedDict

import pytest
from fastapi.testclient import TestClient

from app.engine.scenario_checks import result_notices
from app.models.domain import AdjustmentsData, Form1099INTData, Form1099NECData, W2Data
from app.services.database import init_db
from main import app
from tests.test_historical_federal import YEARS, make, values

# Standard Deduction Worksheet for Dependents, line 2: the amount added to earned income.
ADDON = {2021: 350, 2022: 400, 2023: 400, 2024: 450, 2025: 450}
FLOOR = {2021: 1100, 2022: 1150, 2023: 1250, 2024: 1300, 2025: 1350}
SINGLE = {2021: 12550, 2022: 12950, 2023: 13850, 2024: 14600, 2025: 15750}
BLIND_SINGLE = {2021: 1700, 2022: 1750, 2023: 1850, 2024: 1950, 2025: 2000}
PAGES = Path("app/templates/pages")


class _Care(TypedDict):
    dependent_care_expenses: Decimal
    dependent_care_qualifying_persons: int


ONE: _Care = {"dependent_care_expenses": Decimal(3000), "dependent_care_qualifying_persons": 1}
TWO: _Care = {"dependent_care_expenses": Decimal(6000), "dependent_care_qualifying_persons": 2}


def _nec(amount: int | str) -> list[Form1099NECData]:
    return [Form1099NECData(nonemployee_compensation=Decimal(amount))]


def _w2(amount: int) -> list[W2Data]:
    return [W2Data(wages=Decimal(amount))]


def _interest(amount: int) -> list[Form1099INTData]:
    return [Form1099INTData(interest_income=Decimal(amount))]


# ── Standard Deduction Worksheet for Dependents ─────────────


@pytest.mark.parametrize(
    ("year", "taxable", "tax"),
    [(2021, 1650, 166), (2022, 1600, 161), (2023, 1600, 161), (2024, 1550, 156), (2025, 1550, 156)],
)
def test_dependent_standard_deduction_subtracts_the_se_tax_deduction(
    year: int, taxable: int, tax: int
) -> None:
    """The issue's example: $5,000 of 1099-NEC income and $2,000 of interest.

    Schedule SE: 5,000 x 92.35% = 4,617.50; x 12.4% = 572.57; x 2.9% = 133.91;
    line 12 = 706; line 13 = 353. Earned income 5,000 - 353 = 4,647.
    """
    primary = {"form_1099_necs": _nec(5000), "form_1099_ints": _interest(2000)}
    got = values(make(year, primary=primary, can_be_claimed_as_dependent=True))
    assert got["se.deduction"] == 353
    assert got["deductions.dependent_earned_income"] == 4647
    assert got["deductions.standard_total"] == 4647 + ADDON[year]
    assert got["agi.total"] == 6647
    assert got["taxable_income"] == taxable
    assert got["tax.brackets"] == tax
    assert got["refund_or_owed"] == -(tax + 706)


@pytest.mark.parametrize(
    ("year", "nec", "deduction"),
    [(2021, 800, 57), (2022, 800, 57), (2023, 900, 64), (2024, 900, 64), (2025, 950, 67)],
)
def test_dependent_minimum_applies_once_the_deduction_is_subtracted(
    year: int, nec: int, deduction: int
) -> None:
    """Line 2: earned income after the deduction is not more than FLOOR - ADDON."""
    primary = {"form_1099_necs": _nec(nec), "form_1099_ints": _interest(2000)}
    got = values(make(year, primary=primary, can_be_claimed_as_dependent=True))
    assert got["se.deduction"] == deduction
    assert nec > FLOOR[year] - ADDON[year] >= nec - deduction
    assert got["deductions.dependent_earned_income"] == nec - deduction
    assert got["deductions.standard_total"] == FLOOR[year]


@pytest.mark.parametrize("year", YEARS)
def test_dependent_earned_income_adds_wages_to_the_net_self_employment(year: int) -> None:
    # 3,000 x 92.35% = 2,770.50; x 15.3% = 423.88; line 12 = 424; line 13 = 212.
    over = {"w2s": _w2(2000), "form_1099_necs": _nec(3000), "form_1099_ints": _interest(2000)}
    got = values(make(year, primary=over, can_be_claimed_as_dependent=True))
    assert got["deductions.dependent_earned_income"] == 4788
    assert got["deductions.standard_total"] == 4788 + ADDON[year]


@pytest.mark.parametrize("year", YEARS)
def test_dependent_joint_return_uses_both_spouses_and_the_whole_line_15(year: int) -> None:
    # Spouse: 6,000 x 92.35% = 5,541.00; x 15.3% = 847.77; line 12 = 848; line 13 = 424.
    got = values(
        make(
            year,
            "mfj",
            primary={"w2s": _w2(2000), "form_1099_ints": _interest(1000)},
            spouse={"form_1099_necs": _nec(6000)},
            can_be_claimed_as_dependent=True,
        )
    )
    assert got["deductions.dependent_earned_income"] == 2000 + 6000 - 424
    assert got["deductions.standard_total"] == 7576 + ADDON[year]


@pytest.mark.parametrize("year", YEARS)
def test_dependent_additional_amount_is_added_after_the_subtraction(year: int) -> None:
    # Worksheet line 4b is added to line 4a, which is figured from 5,000 - 353.
    blind = {"form_1099_necs": _nec(5000), "is_blind": True}
    got = values(make(year, primary=blind, can_be_claimed_as_dependent=True))
    assert got["deductions.dependent_earned_income"] == 4647
    assert got["deductions.standard_total"] == 4647 + ADDON[year] + BLIND_SINGLE[year]
    # 20,000 of 1099-NEC income: line 13 = 1,413.
    high = {"form_1099_necs": _nec(20000)}
    got = values(make(year, primary=high, can_be_claimed_as_dependent=True))
    assert got["deductions.dependent_earned_income"] == 18587


# The tests below, down to the Form 2441 heading, read only rules that exist without the fix: they hold
# before it and after it.


@pytest.mark.parametrize("year", YEARS)
def test_dependent_regular_limit_still_caps_the_deduction(year: int) -> None:
    # 18,587 + add-on is over worksheet line 3 (20,000 + add-on was too).
    high = {"form_1099_necs": _nec(20000)}
    got = values(make(year, primary=high, can_be_claimed_as_dependent=True))
    assert got["deductions.standard_total"] == SINGLE[year]


@pytest.mark.parametrize("year", YEARS)
def test_standard_deduction_unchanged_when_nobody_can_claim_the_filer(year: int) -> None:
    primary = {"form_1099_necs": _nec(5000), "form_1099_ints": _interest(2000)}
    assert values(make(year, primary=primary))["deductions.standard_total"] == SINGLE[year]
    wages = values(make(year, wages=5000, can_be_claimed_as_dependent=True))
    assert wages["deductions.standard_total"] == 5000 + ADDON[year]


@pytest.mark.parametrize("year", YEARS)
def test_dependent_earned_income_unchanged_under_the_floor_or_with_a_loss(year: int) -> None:
    # 430 x 92.35% = 397.11, under $400: no Schedule SE, nothing to subtract.
    under = {"w2s": _w2(2000), "form_1099_necs": _nec(430), "form_1099_ints": _interest(2000)}
    got = values(make(year, primary=under, can_be_claimed_as_dependent=True))
    assert got["se.deduction"] == 0
    assert got["deductions.standard_total"] == 2430 + ADDON[year]
    # Schedule 1 line 3 is "Business income or (loss)" and the footnote takes the
    # total, so a loss lowers wages. No Schedule SE tax, so no line 15 either.
    # The web form refuses negative amounts; this is reachable only in the model.
    loss = {"w2s": _w2(5000), "form_1099_necs": _nec(-3000), "form_1099_ints": _interest(2000)}
    got = values(make(year, primary=loss, can_be_claimed_as_dependent=True))
    assert got["se.deduction"] == 0
    assert got["deductions.standard_total"] == 2000 + ADDON[year]


@pytest.mark.parametrize("year", YEARS)
def test_manual_se_deduction_without_1099_nec_is_not_subtracted(year: int) -> None:
    """The manual Schedule 1 line 15 field applies only without 1099-NEC income.

    The self-employment income it belongs to is then not in the app's earned
    income either, so nothing is subtracted (same as the EIC and IRA rules).
    """
    manual = AdjustmentsData(self_employment_tax_deduction=Decimal(500))
    got = values(make(year, wages=4000, adjustments=manual, can_be_claimed_as_dependent=True))
    assert got["adjustments.se_tax"] == 500
    assert got["deductions.standard_total"] == 4000 + ADDON[year]
    care = values(make(year, "hoh", wages=2000, adjustments=manual, other_income=Decimal(30000), **ONE))
    assert care["credits.care.eligible_expenses"] == 2000


# ── Form 2441 lines 4 and 5 ─────────────────────────────────


@pytest.mark.parametrize(
    ("year", "credit", "refund"),
    [(2021, 1162, 856), (2022, 604, -1042), (2023, 604, -902), (2024, 604, -792), (2025, 604, -617)],
)
def test_care_credit_earned_income_is_net_of_the_se_tax_deduction(
    year: int, credit: int, refund: int
) -> None:
    """Head of household, $2,500 of 1099-NEC income, $30,000 of other income.

    Schedule SE: 2,500 x 92.35% = 2,308.75; x 12.4% = 286.29; x 2.9% = 66.95;
    line 12 = 353; line 13 = 177 (176.50 rounded). Form 2441 line 4 = 2,323,
    line 6 = 2,323, line 7 = 32,323: 2021 decimal .50, later years .26.
    """
    primary = {"form_1099_necs": _nec(2500)}
    inputs = make(year, "hoh", primary=primary, other_income=Decimal(30000), **ONE)
    got = values(inputs)
    assert got["se.primary_deduction"] == 177
    assert got["credits.care.earned_primary"] == 2323
    assert got["credits.care.earned_cap"] == 2323
    assert got["credits.care.eligible_expenses"] == 2323
    assert got["agi.total"] == 32323
    assert got["credits.care.final"] == credit
    assert got["refund_or_owed"] == refund
    assert not [n for n in result_notices(inputs) if n.startswith("Dependent care credit")]


@pytest.mark.parametrize(("year", "credit"), [(2021, 929), (2022, 372), (2023, 372), (2024, 372), (2025, 372)])
def test_care_credit_takes_each_spouse_own_deduction(year: int, credit: int) -> None:
    """Line 13 is 353 for the first spouse (5,000) and 142 for the second (2,000).

    Second spouse: 2,000 x 92.35% = 1,847.00; x 15.3% = 282.59; line 12 = 283;
    line 13 = 142 (141.50 rounded). Line 5 = 1,858, not 2,000 - 495.
    """
    got = values(
        make(
            year,
            "mfj",
            primary={"form_1099_necs": _nec(5000)},
            spouse={"form_1099_necs": _nec(2000)},
            other_income=Decimal(40000),
            **TWO,
        )
    )
    assert got["credits.care.earned_primary"] == 4647
    assert got["credits.care.earned_spouse"] == 1858
    assert got["credits.care.earned_cap"] == 1858
    assert got["agi.total"] == 46505
    assert got["credits.care.final"] == credit


@pytest.mark.parametrize(
    ("year", "credit", "refund"),
    [(2021, 1859, -143), (2022, 743, -3950), (2023, 743, -3705), (2024, 743, -3501), (2025, 743, -3212)],
)
def test_care_credit_spouse_with_only_self_employment(year: int, credit: int, refund: int) -> None:
    # Spouse: 4,000 x 92.35% = 3,694.00; x 15.3% = 565.19; line 12 = 565; line 13 = 283.
    got = values(
        make(year, "mfj", primary={"w2s": _w2(60000)}, spouse={"form_1099_necs": _nec(4000)}, **TWO)
    )
    assert got["credits.care.earned_primary"] == 60000
    assert got["credits.care.earned_spouse"] == 3717
    assert got["credits.care.eligible_expenses"] == 3717
    assert got["credits.care.final"] == credit
    assert got["refund_or_owed"] == refund


@pytest.mark.parametrize(("year", "credit"), [(2021, 1894), (2022, 758), (2023, 758), (2024, 758), (2025, 758)])
def test_care_credit_wages_plus_self_employment_for_one_spouse(year: int, credit: int) -> None:
    # 3,000 of 1099-NEC income: line 13 = 212. Line 4 = 1,000 + 3,000 - 212.
    got = values(
        make(
            year,
            "mfj",
            primary={"w2s": _w2(1000), "form_1099_necs": _nec(3000)},
            spouse={"w2s": _w2(50000)},
            **TWO,
        )
    )
    assert got["credits.care.earned_primary"] == 3788
    assert got["credits.care.earned_cap"] == 3788
    assert got["credits.care.final"] == credit


def test_care_credit_keeps_cents_and_a_loss_reduces_wages() -> None:
    # 2,750.55 x 92.35% = 2,540.13; x 12.4% = 314.98; x 2.9% = 73.66; 389; line 13 = 195.
    cents = make(2024, primary={"form_1099_necs": _nec("2750.55")}, other_income=Decimal(20000), **ONE)
    got = values(cents)
    assert got["credits.care.earned_primary"] == Decimal("2555.55")
    assert got["credits.care.final"] == 792  # 2,555.55 x .31 (line 7 = 22,555.55)
    # "You must reduce your earned income by any loss from self-employment."
    loss = {"w2s": _w2(5000), "form_1099_necs": _nec(-3000)}
    got = values(make(2024, primary=loss, other_income=Decimal(20000), **ONE))
    assert got["credits.care.earned_primary"] == 2000
    assert got["credits.care.eligible_expenses"] == 2000


@pytest.mark.parametrize("year", YEARS)
def test_care_credit_earned_income_without_a_deduction_or_above_the_limit(year: int) -> None:
    # 430 x 92.35% = 397.11, under $400: no deduction (Pub. 503 still counts the income).
    small = values(
        make(year, "hoh", primary={"form_1099_necs": _nec(430)}, other_income=Decimal(30000), **ONE)
    )
    assert small["credits.care.earned_primary"] == 430
    # 40,000 of 1099-NEC income: line 13 = 2,826; line 4 = 37,174 is far above line 3.
    large = values(make(year, primary={"form_1099_necs": _nec(40000)}, **ONE))
    assert large["credits.care.earned_primary"] == 37174


@pytest.mark.parametrize("year", YEARS)
def test_care_credit_unchanged_without_a_deduction_or_above_the_limit(year: int) -> None:
    """Reads only rules that exist without the fix: holds before it and after it."""
    rate = Decimal("0.50") if year == 2021 else Decimal("0.27")
    small = values(
        make(year, "hoh", primary={"form_1099_necs": _nec(430)}, other_income=Decimal(30000), **ONE)
    )
    assert small["credits.care.eligible_expenses"] == 430
    assert small["credits.care.final"] == (430 * rate).quantize(Decimal(1), "ROUND_HALF_UP")
    wages = values(make(year, wages=30000, **ONE))
    assert wages["credits.care.earned_cap"] == 30000
    assert wages["credits.care.final"] == 3000 * rate
    # Line 7 = 37,174: 2021 decimal .50, later years .23 (37,000-39,000).
    large = values(make(year, primary={"form_1099_necs": _nec(40000)}, **ONE))
    assert large["credits.care.eligible_expenses"] == 3000
    assert large["credits.care.final"] == (1500 if year == 2021 else 690)
    # "You must reduce your earned income by any loss from self-employment" (model only).
    loss = {"w2s": _w2(5000), "form_1099_necs": _nec(-3000)}
    got = values(make(year, primary=loss, other_income=Decimal(20000), **ONE))
    assert got["credits.care.eligible_expenses"] == 2000


# ── Through the web form ────────────────────────────────────


@pytest.mark.parametrize(
    ("year", "shown"),
    [("2021", "$4,997"), ("2022", "$5,047"), ("2023", "$5,047"), ("2024", "$5,097"), ("2025", "$5,097")],
)
def test_issue_example_through_the_calculate_form(year: str, shown: str) -> None:
    init_db()
    client = TestClient(app, base_url="http://localhost")
    client.cookies.set("csrf", "token")
    form = {
        "csrf_token": "token",
        "tax_year": year,
        "filing_status": "single",
        "p_first": "Pat",
        "p_last": "Sample",
        "p_age": "20",
        "p_1099nec_0_compensation": "5000",
        "p_1099int_0_interest": "2000",
        "claimed_dependent": "1",
        "qc_of_another": "no",
        "eip3": "0",
        "advance_ctc": "0",
    }
    response = client.post("/calculate", data=form)
    assert response.status_code == 200, response.text
    page = unescape(response.text)
    assert shown in page.split("Standard Deduction")[1][:200]


# ── The known limits are gone ───────────────────────────────


def test_limits_are_no_longer_listed() -> None:
    page = (PAGES / "calculate.html").read_text()
    roadmap = Path("ROADMAP.md").read_text().split("### M41")[1].split("## Phase")[0]
    for text in (page, roadmap):
        assert "not reduced by the deductible part of self-employment tax" not in text
        assert "does not reduce 1099-NEC income" not in text
