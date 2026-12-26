# SPDX-License-Identifier: AGPL-3.0-or-later
"""Schedule 8812 Part II-B: three or more qualifying children (lines 21 to 27).

Schedule 8812 (Form 1040) for 2022 to 2025, question after line 20 and lines 21
to 26; the Additional Medicare Tax and RRTA Tax Worksheet in its instructions;
Schedule 3 line 11 in the Form 1040 instructions. For 2021 the part is open only
to filers without a US main home, whom the app refuses. All households are made
up.
"""

from decimal import Decimal
from pathlib import Path

import pytest
from starlette.datastructures import FormData

from app.engine.calculator import CalculationEngine, known_input_refs
from app.engine.scenario_checks import UnsupportedScenarioError
from app.engine.whatif import WhatIfEngine
from app.models.domain import (
    AdjustmentsData,
    Form1099INTData,
    Form1099NECData,
    TaxReturnInput,
    TinType,
    W2Data,
)
from app.route_helpers.form_parsing import parse_tax_input_from_form
from app.services.csv_import import import_csv
from tests.test_historical_federal import PACKS, make, values

YEARS = [2022, 2023, 2024, 2025]
PER_CHILD = {2022: 1500, 2023: 1600, 2024: 1700, 2025: 1700}
# Schedule 3 line 11 in the Form 1040 instructions for each year.
SS_MAX = {2022: "9114.00", 2023: "9932.40", 2024: "10453.20", 2025: "10918.20"}
PAGES = Path("app/templates/pages")


def _w2(
    box1: str,
    box4: str | None = None,
    box6: str = "0",
    box3: str | None = None,
    box5: str = "0",
) -> W2Data:
    return W2Data(
        wages=Decimal(box1),
        social_security_wages=None if box3 is None else Decimal(box3),
        social_security_tax=None if box4 is None else Decimal(box4),
        medicare_wages=Decimal(box5),
        medicare_tax=Decimal(box6),
    )


def _family(
    year: int, status: str, *w2s: W2Data, children: int = 3, **primary: object
) -> TaxReturnInput:
    return make(year, status, qualifying_children=children, primary={"w2s": list(w2s), **primary})


# ─── The part raises the credit ──────────────────────────────


@pytest.mark.parametrize("year", YEARS)
def test_payroll_taxes_refund_when_earned_income_is_at_the_floor(year: int) -> None:
    """$2,500 of wages: line 20 is zero, line 21 is 155.00 + 36.25 = 191.25."""
    got = values(_family(year, "mfs", _w2("2500", "155.00", "36.25")))
    assert got["credits.actc.cap"] == 3 * PER_CHILD[year]
    assert got["credits.actc.phase_in"] == 0
    assert got["credits.actc.three_children"] == 1
    assert got["credits.actc.payroll_taxes"] == 191
    assert got["credits.actc.part_iib"] == 191
    assert got["credits.actc.final"] == 191
    assert got["refund_or_owed"] == 191


@pytest.mark.parametrize("year", YEARS)
def test_investment_income_bars_the_eic_so_the_taxes_count(year: int) -> None:
    """Head of household, $12,000 of interest: no EIC, no tax, Part II-B gives $191."""
    got = values(
        _family(
            year,
            "hoh",
            _w2("2500", "155.00", "36.25"),
            form_1099_ints=[Form1099INTData(interest_income=Decimal("12000"))],
        )
    )
    assert got["credits.eic.final"] == 0
    assert got["tax.total_before_credits"] == 0
    assert got["credits.actc.final"] == 191


@pytest.mark.parametrize("year", YEARS)
def test_retirement_deferrals_make_the_gap_larger(year: int) -> None:
    """Box 1 $6,000, boxes 3 and 5 $12,000: 744 + 174 = 918 beats 15% of 3,500 = 525."""
    got = values(_family(year, "mfs", _w2("6000", "744.00", "174.00", "12000", "12000")))
    assert got["credits.actc.phase_in"] == 525
    assert got["credits.actc.part_iib"] == 918
    assert got["credits.actc.final"] == 918


@pytest.mark.parametrize("year", YEARS)
def test_both_spouses_boxes_are_added(year: int) -> None:
    """A spouse with an ITIN bars the EIC: 186 + 43.50 + 62 + 14.50 = 306 beats 225."""
    inputs = make(
        year,
        "mfj",
        qualifying_children=3,
        primary={"w2s": [_w2("3000", "186.00", "43.50")]},
        spouse={"tin_type": TinType.ITIN, "w2s": [_w2("1000", "62.00", "14.50")]},
    )
    got = values(inputs)
    assert got["credits.eic.final"] == 0
    assert got["credits.actc.phase_in"] == 225
    assert got["credits.actc.payroll_taxes"] == 306
    assert got["credits.actc.final"] == 306


@pytest.mark.parametrize("year", YEARS)
def test_half_of_self_employment_tax_counts(year: int) -> None:
    """$2,690 of 1099-NEC income: SE tax 380, half 190, earned income 2,500."""
    inputs = make(
        year,
        "mfs",
        qualifying_children=3,
        primary={
            "form_1099_necs": [Form1099NECData(nonemployee_compensation=Decimal("2690"))]
        },
    )
    got = values(inputs)
    assert got["se.total"] == 380
    assert got["adjustments.se_tax"] == 190
    assert got["credits.actc.earned_income"] == 2500
    assert got["credits.actc.phase_in"] == 0
    assert got["credits.actc.part_iib"] == 190
    assert got["credits.actc.final"] == 190
    assert got["refund_or_owed"] == -190


def test_line_17_still_caps_the_credit() -> None:
    """2024 single, taxable income $48,800: tax 5,795 leaves 205 of the credit."""
    got = values(
        _family(
            2024,
            "single",
            _w2("3000", "186.00", "43.50"),
            form_1099_ints=[Form1099INTData(interest_income=Decimal("60400"))],
        )
    )
    assert got["taxable_income"] == 48800
    assert got["tax.total_before_credits"] == 5795
    assert got["credits.actc.unused"] == 205
    assert got["credits.actc.phase_in"] == 75
    assert got["credits.actc.part_iib"] == 230  # 229.50 rounds up
    assert got["credits.actc.final"] == 205


def test_a_small_eic_is_subtracted_and_the_rest_counts() -> None:
    """2024 single, wages 2,500 plus 57,000 of other income (AGI 59,500).

    EIC Table, 59,500-59,550, three children, single: 79. Tax Table,
    44,900-44,950, single: 5,159, so line 16a = 841. Line 25 = 191 - 79 = 112.
    """
    inputs = make(
        2024,
        "single",
        qualifying_children=3,
        other_income=Decimal("57000"),
        primary={"w2s": [_w2("2500", "155.00", "36.25")]},
    )
    got = values(inputs)
    assert got["tax.total_before_credits"] == 5159
    assert got["credits.actc.unused"] == 841
    assert got["credits.eic.final"] == 79
    assert got["credits.actc.phase_in"] == 0
    assert got["credits.actc.part_iib"] == 112
    assert got["credits.actc.final"] == 112


# ─── Returns the part does not change ───────────────────────


@pytest.mark.parametrize("year", YEARS)
def test_the_eic_is_subtracted_first(year: int) -> None:
    """$4,000 of wages: the EIC of 1,811 exceeds 248 + 58, so line 25 is zero."""
    got = values(_family(year, "single", _w2("4000", "248.00", "58.00")))
    assert got["credits.eic.final"] == 1811
    assert got["credits.actc.payroll_taxes"] == 306
    assert got["credits.actc.part_iib"] == 0
    assert got["credits.actc.final"] == 225


@pytest.mark.parametrize("year", YEARS)
def test_two_children_never_use_the_part(year: int) -> None:
    got = values(_family(year, "mfs", _w2("2500", "155.00", "36.25"), children=2))
    assert got["credits.actc.three_children"] == 0
    assert got["credits.actc.part_iib"] == 191
    assert got["credits.actc.final"] == 0


@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("status", ["single", "mfj", "mfs", "hoh"])
@pytest.mark.parametrize("children", [0, 1, 2, 3, 5])
@pytest.mark.parametrize("wages", [0, 9000, 30000, 70000, 160000])
def test_credit_never_falls_below_part_ii_a(
    year: int, status: str, children: int, wages: int
) -> None:
    box4 = Decimal(wages) * Decimal("0.062")
    box6 = Decimal(wages) * Decimal("0.0145")
    got = values(_family(year, status, _w2(str(wages), str(box4), str(box6)), children=children))
    part_ii_a = min(got["credits.actc.unused"], got["credits.actc.cap"], got["credits.actc.phase_in"])
    # 7.65% of wages cannot exceed 15% of wages over $2,500 from $5,103 of wages up.
    assert got["credits.actc.final"] == part_ii_a


@pytest.mark.parametrize("year", YEARS)
def test_hand_entered_se_deduction_is_not_counted(year: int) -> None:
    """Without 1099-NEC income the app charges no SE tax and sees no earned income.

    Line 22 therefore reads the computed deduction (se.deduction), as the
    earned income rule does, not the typed Schedule 1 line 15 amount.
    """
    inputs = make(
        year,
        "mfs",
        qualifying_children=3,
        adjustments=AdjustmentsData(self_employment_tax_deduction=Decimal("5000")),
    )
    got = values(inputs)
    assert got["adjustments.se_tax"] == 5000
    assert got["se.total"] == 0
    assert got["credits.actc.part_iib"] == 0
    assert got["credits.actc.final"] == 0
    assert got["refund_or_owed"] == 0


def test_2021_has_no_part_ii_b() -> None:
    """Schedule 8812 (2021) Part I-B: the whole credit is refundable with a US home."""
    got = values(_family(2021, "mfs", _w2("2500", "155.00", "36.25")))
    assert got["credits.actc.final"] == 9000
    assert "credits.actc.part_iib" not in got
    with pytest.raises(UnsupportedScenarioError, match="US main home"):
        values(
            make(2021, "mfs", 2500, qualifying_children=3, us_main_home_over_half_year=False)
        )


# ─── Line 21 worksheet and line 24 ───────────────────────────


@pytest.mark.parametrize("year", YEARS)
def test_additional_medicare_tax_worksheet(year: int) -> None:
    """Joint, $260,000 on one W-2 and $10,000 of 1099-NEC income.

    Box 6 = 3,770 + 540 withheld on wages over $200,000. Form 8959 line 7 =
    0.9% x 10,000 = 90; line 13 = 0.9% x 9,235 = 83.12; line 22 = 540.
    Worksheet: 9,114 + 4,310 + 90 - 540 + 41.56 = 13,015.56.
    """
    inputs = make(
        year,
        "mfj",
        primary={
            "w2s": [_w2("260000", "9114.00", "4310.00", "147000", "260000")],
            "form_1099_necs": [Form1099NECData(nonemployee_compensation=Decimal("10000"))],
        },
    )
    got = values(inputs)
    assert got["addl_medicare.withholding"] == 540
    assert got["credits.actc.payroll_taxes"] == 13016


@pytest.mark.parametrize("year", YEARS)
def test_excess_social_security_is_subtracted_on_line_24(year: int) -> None:
    """Two employers each withheld 6,200: the excess over the year's maximum."""
    job = _w2("100000", "6200.00", "1450.00", "100000", "100000")
    got = values(_family(year, "single", job, job, children=0))
    excess = Decimal("12400") - Decimal(SS_MAX[year])
    assert got["credits.excess_ss.primary"] == excess
    assert got["credits.excess_ss.total"] == excess.quantize(Decimal("1"), "ROUND_HALF_UP")
    assert got["credits.actc.part_iib"] == 15300 - got["credits.excess_ss.total"]
    # The credit itself is still a known limit: nothing is added to payments.
    assert got["total_payments"] == 0


def test_excess_social_security_is_per_person_and_per_employer() -> None:
    def excess(primary: list[str], spouse: list[str]) -> list[str]:
        got = values(
            make(
                2024,
                "mfj",
                primary={"w2s": [_w2("1", box4) for box4 in primary]},
                spouse={"w2s": [_w2("1", box4) for box4 in spouse]},
            )
        )
        return [str(got[f"credits.excess_ss.{who}"]) for who in ("primary", "spouse")]

    assert excess(["9000"], ["9000"]) == ["0.00", "0.00"]
    assert excess(["6000", "6000"], ["3000"]) == ["1546.80", "0.00"]
    # One employer withheld 11,000: its own 546.80 is that employer's to refund.
    assert excess(["11000"], []) == ["0.00", "0.00"]
    assert excess(["11000", "2000"], ["10453.20", "0.80"]) == ["2000.00", "0.80"]


# ─── Blank boxes ─────────────────────────────────────────────


def test_blank_boxes_are_refused_only_when_they_could_matter() -> None:
    with pytest.raises(UnsupportedScenarioError, match="boxes 4 and 6"):
        values(_family(2024, "mfs", _w2("2500")))
    # Box 4 entered, box 6 forgotten.
    with pytest.raises(UnsupportedScenarioError, match="boxes 4 and 6"):
        values(_family(2024, "mfs", _w2("2500", "155.00")))
    # A printed zero is an answer: a job outside Social Security.
    assert values(_family(2024, "mfs", _w2("2500", "0")))["credits.actc.final"] == 0
    # 7.65% of 30,000 = 2,295 is below line 20 = 4,125.
    assert values(_family(2024, "mfs", _w2("30000")))["credits.actc.final"] == 4125
    # The EIC of 1,811 exceeds 7.65% of 4,000 = 306.
    assert values(_family(2024, "single", _w2("4000")))["credits.actc.final"] == 225
    # Two children: the part does not apply.
    assert values(_family(2024, "mfs", _w2("2500"), children=2))["credits.actc.final"] == 0


def test_blank_boxes_3_and_5_are_taken_as_box_1() -> None:
    """Known limit: with boxes 3 to 6 all blank the wage base is Box 1 ("Blank = Box 1").

    7.65% of 6,000 = 459 is below line 20 = 525, so nothing is refused; a W-2
    whose boxes 3 and 5 are larger than Box 1 must have them entered.
    """
    assert values(_family(2024, "mfs", _w2("6000")))["credits.actc.final"] == 525


@pytest.mark.parametrize("year", YEARS)
def test_blank_box_wages_use_the_larger_wage_base(year: int) -> None:
    """Blank box 4 with box 5 = 12,000: up to 918 could be missing, above 525."""
    with pytest.raises(UnsupportedScenarioError, match="Part II-B"):
        values(_family(year, "mfs", _w2("6000", None, "0", None, "12000")))


# Each blank box is bounded by its own rate: box 4 by 6.2% and box 6 by 1.45%
# of the W-2's wages, on top of what the other box already shows.


@pytest.mark.parametrize("year", YEARS)
def test_box_4_entered_and_box_6_empty_cannot_reach_line_20(year: int) -> None:
    """Wages 20,000, box 4 1,240.00: line 20 = 15% x 17,500 = 2,625.

    Box 6 is at most 1.45% x 20,000 = 290, so line 21 is at most 1,530.
    """
    got = values(_family(year, "mfs", _w2("20000", "1240.00")))
    assert got["credits.actc.payroll_taxes"] == 1240
    assert got["credits.actc.part_iib"] == 1240
    assert got["credits.actc.blank_box_effect"] == 0
    assert got["credits.actc.final"] == 2625
    assert got["refund_or_owed"] == 2625


@pytest.mark.parametrize("year", YEARS)
def test_box_6_entered_and_box_4_blank_cannot_reach_line_20(year: int) -> None:
    """Wages 6,000, box 6 87.00: line 20 = 525; box 4 is at most 372, so 459."""
    got = values(_family(year, "mfs", _w2("6000", None, "87.00")))
    assert got["credits.actc.blank_box_effect"] == 0
    assert got["credits.actc.final"] == 525
    # The same W-2 with boxes 3 and 5 printed, and with box 4 entered instead.
    printed = values(_family(year, "mfs", _w2("6000", None, "87.00", "6000", "6000")))
    assert printed["credits.actc.final"] == 525
    assert values(_family(year, "mfs", _w2("6000", "372.00")))["credits.actc.final"] == 525


def test_one_blank_box_is_still_refused_when_it_could_matter() -> None:
    # Box 6 58.00 plus 6.2% x 4,000 = 248 is 306, above line 20 = 225.
    with pytest.raises(UnsupportedScenarioError, match="boxes 4 and 6"):
        values(_family(2024, "mfs", _w2("4000", None, "58.00")))
    # 72.50 + 310 = 382.50 rounds to 383, above line 20 = 375.
    with pytest.raises(UnsupportedScenarioError, match="boxes 4 and 6"):
        values(_family(2024, "mfs", _w2("5000", None, "72.50", "5000", "5000")))
    assert values(_family(2024, "mfs", _w2("5000", "310.00", "72.50")))["credits.actc.final"] == 383
    # Wages 30,000, box 4 1,860.00: 1,860 + 435 = 2,295 is below line 20 = 4,125.
    got = values(_family(2024, "mfs", _w2("30000", "1860.00", "0", "30000", "30000")))
    assert got["credits.actc.final"] == 4125


def test_medicare_wages_beside_an_empty_box_6_are_not_taken_as_no_tax() -> None:
    """A job outside Social Security: box 1 2,500, box 4 a printed 0, box 5 6,000.

    Box 6 is 1.45% x 6,000 = 87.00. Line 20 is zero, line 21 = 0 + 87, line 24
    is zero (no EIC when married filing separately), so the credit is 87.
    """
    with pytest.raises(UnsupportedScenarioError, match="enter boxes 4 and 6 of every W-2"):
        values(_family(2024, "mfs", _w2("2500", "0", "0", None, "6000")))
    got = values(_family(2024, "mfs", _w2("2500", "0", "87.00", None, "6000")))
    assert got["credits.actc.final"] == 87
    # Known limit: with boxes 5 and 6 both empty the printed 0 in box 4 is taken
    # to mean no Medicare tax either. With box 6 = 1.45% x 2,500 the credit is 36.
    assert values(_family(2024, "mfs", _w2("2500", "0")))["credits.actc.final"] == 0
    assert values(_family(2024, "mfs", _w2("2500", "0", "36.25")))["credits.actc.final"] == 36


def test_wages_missing_each_box_are_totalled_separately() -> None:
    def missing(*w2s: W2Data) -> tuple[int, int]:
        inputs = _family(2024, "mfs", *w2s)
        return int(inputs.wages_missing_box_4()), int(inputs.wages_missing_box_6())

    assert missing(_w2("1000")) == (1000, 1000)
    assert missing(_w2("1000", "62.00")) == (0, 1000)
    assert missing(_w2("1000", None, "14.50")) == (1000, 0)
    assert missing(_w2("1000", "62.00", "14.50")) == (0, 0)
    assert missing(_w2("1000", "0")) == (0, 0)
    assert missing(_w2("1000", "0", "0", None, "4000")) == (0, 4000)
    # The larger of boxes 3 + 7 and box 5, box 1 standing in for a blank one.
    assert missing(_w2("1000", None, "0", "3000", "2000")) == (3000, 3000)
    assert missing(_w2("1000", None, "0", None, "2000"), _w2("500", "31.00")) == (2000, 2500)
    # Box 4 is the tax on boxes 3 and 7: once box 3 is entered, box 5 says
    # nothing more about a blank box 4. Box 6 keeps the larger base.
    assert missing(_w2("1000", None, "0", "500", "2000")) == (500, 2000)
    assert missing(_w2("3000", None, "43.50", "0", "3000")) == (0, 0)
    tipped = W2Data(
        wages=Decimal("1500"), social_security_wages=Decimal("1000"), tips=Decimal("200")
    )
    assert missing(tipped) == (1200, 1500)


@pytest.mark.parametrize("year", YEARS)
def test_blank_box_4_beside_a_typed_zero_in_box_3_can_only_be_zero(year: int) -> None:
    """Box 1 3,000, box 3 a typed 0, box 5 3,000, box 6 43.50, box 4 blank.

    No Social Security wages, so no Social Security tax: box 4 is 0 whether typed
    or not. Line 20 = 15% x 500 = 75; line 21 = 43.50, rounded 44; credit 75.
    """
    blank = values(_family(year, "mfs", _w2("3000", None, "43.50", "0", "3000")))
    assert blank["credits.actc.blank_box_effect"] == 0
    assert blank["credits.actc.final"] == 75
    typed = values(_family(year, "mfs", _w2("3000", "0", "43.50", "0", "3000")))
    assert typed["credits.actc.final"] == 75
    # Box 3 = 3,000 instead: box 4 could be 186, and 186 + 43.50 is above 75.
    with pytest.raises(UnsupportedScenarioError, match="boxes 4 and 6"):
        values(_family(year, "mfs", _w2("3000", None, "43.50", "3000", "3000")))
    # Box 3 blank: box 1 stands in for it, so the same refusal.
    with pytest.raises(UnsupportedScenarioError, match="boxes 4 and 6"):
        values(_family(year, "mfs", _w2("3000", None, "43.50", None, "3000")))


# The most a blank box can hold is added to the entered taxes before rounding,
# and the sum is rounded once, as line 21 is. Adding it to the rounded line 21
# missed a dollar in one direction and refused a return in the other.


def _box(
    box1: str, box3: str, box4: str | None, box5: str, box6: str, box7: str | None = None
) -> W2Data:
    return W2Data(
        wages=Decimal(box1),
        social_security_wages=Decimal(box3),
        social_security_tax=None if box4 is None else Decimal(box4),
        medicare_wages=Decimal(box5),
        medicare_tax=Decimal(box6),
        tips=None if box7 is None else Decimal(box7),
    )


# Head of household, three children, interest 20,000 (no earned income credit;
# earned income under 2,500, so line 20 is zero). W-2 A: box 3 210.32, box 4
# 13.04, box 6 3.44. W-2 B: box 3 1.00, box 4 blank, box 6 0.01. Entered taxes
# 16.49, line 21 = 16. Box 4 of W-2 B can be 6.2% x 1.00 = 0.06: 16.55, line 21
# = 17 and a credit of 17. The check added 0.062 to the rounded 16 and saw 16.
@pytest.mark.parametrize("year", YEARS)
def test_a_blank_box_that_tips_the_rounding_is_refused(year: int) -> None:
    def family(box4: str | None) -> dict[str, Decimal]:
        first = _box("237.24", "210.32", "13.04", "237.24", "3.44")
        second = _box("1.00", "1.00", box4, "1.00", "0.01")
        interest = [Form1099INTData(interest_income=Decimal(20000))]
        return values(_family(year, "hoh", first, second, form_1099_ints=interest))

    with pytest.raises(UnsupportedScenarioError, match="boxes 4 and 6"):
        family(None)
    assert family("0.06")["credits.actc.final"] == 17
    assert family("0")["credits.actc.final"] == 16


# Head of household, three children, 1099-NEC -6,386, interest 21,279. W-2 A:
# box 3 a typed 0, box 4 8.41, box 6 1.97. W-2 B: box 3 a typed 0, box 7 14.01,
# box 4 blank, box 6 3.21. Entered taxes 13.59, line 21 = 14. Box 4 of W-2 B is
# at most 6.2% x 14.01 = 0.87: 14.46, still 14. The check added 0.87 to the
# rounded 14, saw 15 and refused a return that no entry could change.
@pytest.mark.parametrize("year", YEARS)
def test_a_blank_box_that_cannot_tip_the_rounding_is_computed(year: int) -> None:
    def family(box4: str | None) -> dict[str, Decimal]:
        first = _box("131", "0", "8.41", "135.70", "1.97")
        second = _box("221.09", "0", box4, "221.09", "3.21", "14.01")
        return values(
            _family(
                year,
                "hoh",
                first,
                second,
                form_1099_ints=[Form1099INTData(interest_income=Decimal(21279))],
                form_1099_necs=[Form1099NECData(nonemployee_compensation=Decimal(-6386))],
            )
        )

    got = family(None)
    assert got["credits.actc.payroll_taxes"] == 14
    assert got["credits.actc.payroll_taxes_if_filled"] == 14
    assert got["credits.actc.blank_box_effect"] == 0
    assert got["credits.actc.final"] == 14
    assert family("0.87")["credits.actc.final"] == 14


# Line 21 with every blank box at its most: wages 6,000, box 6 87.00, box 4
# blank: 87 + 6.2% x 6,000 = 459. Nothing blank: the same as line 21.
@pytest.mark.parametrize("year", YEARS)
def test_line_21_with_the_blank_boxes_filled(year: int) -> None:
    got = values(_family(year, "mfs", _w2("6000", None, "87.00")))
    assert got["credits.actc.payroll_taxes"] == 87
    assert got["credits.actc.payroll_taxes_if_filled"] == 459
    got = values(_family(year, "mfs", _w2("12500", "775", "181.25")))
    assert got["credits.actc.payroll_taxes"] == 956
    assert got["credits.actc.payroll_taxes_if_filled"] == 956


# ─── Line labels in the audit trace ──────────────────────────


@pytest.mark.parametrize("year", YEARS)
def test_trace_labels_match_the_form(year: int) -> None:
    """Wages 12,500: line 19 is 10,000, line 20 is 1,500, line 21 is 775 + 181.25."""
    engine = CalculationEngine(PACKS[year], _family(year, "mfs", _w2("12500", "775", "181.25")))
    labelled: dict[str, list[str]] = {}
    for node in engine.run().trace:
        labelled.setdefault(node.form_line, []).append(node.result["value"])
    assert labelled["Form 8812 Line 20"] == ["1500"]
    assert labelled["Form 8812 Line 21"] == ["956"]
    assert labelled["Form 8812 Line 25"] == ["956"]
    assert "Form 8812 Line 19" not in labelled


# ─── What-if: the combat pay election and line 24 ────────────


def _soldier(
    year: int, box1: str, fica_wages: str, combat: str, children: int = 3,
    withheld: bool = True,
) -> TaxReturnInput:
    """Single, age 40; boxes 4 and 6 are 6.2% and 1.45% of boxes 3 and 5."""
    pay = Decimal(fica_wages)
    w2 = _w2(
        box1,
        str(pay * Decimal("0.062")) if withheld else None,
        str(pay * Decimal("0.0145")) if withheld else "0",
        fica_wages,
        fica_wages,
    )
    return _family(
        year, "single", w2, children=children, nontaxable_combat_pay=Decimal(combat),
        is_active_duty_military=True,
    )


@pytest.mark.parametrize("year", YEARS)
def test_whatif_no_election_refigures_the_additional_child_tax_credit(year: int) -> None:
    """Box 1 zero, boxes 3 and 5 3,000 (186.00 and 43.50 withheld), combat pay 3,000.

    Elected: EIC Table 3,000-3,050, three children, 1,361; line 18a 3,000, line
    20 = 75; line 23 = 230 (229.50), line 24 = 1,361, line 25 = 0; refund 1,436.
    Not elected: no earned income for the EIC, so line 24 = 0, line 25 = 230,
    line 26 = 230; refund 230. Combat pay stays on line 18a either way.
    """
    comp = WhatIfEngine(PACKS[year]).compare_combat_pay_election(
        _soldier(year, "0", "3000", "3000")
    )
    assert comp.scenario_a.refund_or_owed == 1436
    assert comp.scenario_b.refund_or_owed == 230
    assert comp.savings == 1206
    assert comp.recommendation == "elect combat pay"
    assert comp.diffs == [
        {"metric": "earned_income_credit", "a": "1361", "b": "0"},
        {"metric": "additional_child_tax_credit", "a": "75", "b": "230"},
        {"metric": "refund_or_owed", "a": "1436", "b": "230"},
    ]


@pytest.mark.parametrize(
    ("box1", "fica_wages", "combat", "children", "elected", "not_elected"),
    [
        # EIC 45% x 5,025 = 2,261 and line 20 = 375; without it 310 + 72.50 = 383.
        ("0", "5000", "5000", 3, 2636, 383),
        # EIC 2,036 (4,500-4,550) and line 20 = 300; without the election the EIC
        # is 236 (500-550) and line 25 = 620 + 145 - 236 = 529.
        ("500", "10000", "4000", 3, 2336, 765),
        # Line 25 = 248 + 58 - 236 = 70 stays under line 20 = 225: the EIC alone,
        # 1,811 against 236, separates the two.
        ("500", "4000", "3500", 3, 2036, 461),
        # Two children: Part II-B is closed. EIC 40% x 3,025 = 1,210.
        ("0", "3000", "3000", 2, 1285, 75),
    ],
)
def test_whatif_no_election_cases(
    box1: str, fica_wages: str, combat: str, children: int, elected: int, not_elected: int
) -> None:
    comp = WhatIfEngine(PACKS[2024]).compare_combat_pay_election(
        _soldier(2024, box1, fica_wages, combat, children)
    )
    assert comp.scenario_a.refund_or_owed == elected
    assert comp.scenario_b.refund_or_owed == not_elected
    assert comp.savings == elected - not_elected
    assert comp.scenario_a.total_tax == comp.scenario_b.total_tax == 0


def test_whatif_2021_differs_by_the_eic_only() -> None:
    """2021 has no Part II-B: 9,000 of child tax credit and 5,600 of rebate either way."""
    inputs = _soldier(2021, "0", "3000", "3000")
    comp = WhatIfEngine(PACKS[2021]).compare_combat_pay_election(inputs)
    assert comp.scenario_a.refund_or_owed == 9000 + 5600 + 1361
    assert comp.scenario_b.refund_or_owed == 9000 + 5600
    assert [d["metric"] for d in comp.diffs] == ["earned_income_credit", "refund_or_owed"]


def test_whatif_refuses_blank_boxes_that_matter_only_without_the_election() -> None:
    """Elected, the EIC of 1,361 swallows any 7.65% of 3,000; not elected, 230 counts."""
    inputs = _soldier(2024, "0", "3000", "3000", withheld=False)
    assert values(inputs)["credits.actc.final"] == 75
    with pytest.raises(UnsupportedScenarioError, match="boxes 4 and 6"):
        WhatIfEngine(PACKS[2024]).compare_combat_pay_election(inputs)


# ─── Entering box 4 ──────────────────────────────────────────


def _form(**fields: str) -> FormData:
    base = {"tax_year": "2024", "filing_status": "mfj", "p_first": "A", "p_last": "B"}
    return FormData({**base, **fields})


def test_form_reads_box_4_and_tells_blank_from_zero() -> None:
    inputs = parse_tax_input_from_form(
        _form(
            p_w2_0_wages="100",
            p_w2_0_ss_withheld="6.20",
            p_w2_1_wages="100",
            p_w2_2_wages="100",
            p_w2_2_ss_withheld="0",
            s_first="C",
            s_w2_0_ss_withheld="5",
        ),
        [2021, 2022, 2023, 2024, 2025],
    )
    entered, blank, zero = inputs.taxpayers[0].w2s
    assert entered.social_security_tax == Decimal("6.20")
    assert blank.social_security_tax is None
    assert zero.social_security_tax == 0
    assert inputs.taxpayers[1].w2s[0].social_security_tax == 5


@pytest.mark.parametrize(
    "path",
    [PAGES / "calculate.html", PAGES / "whatif.html", Path("app/static/js/forms.js")],
)
def test_every_w2_row_has_box_4(path: Path) -> None:
    text = path.read_text()
    assert text.count('_ss_withheld"') == text.count('_medicare_withheld"') > 0


def test_csv_import_reads_box_4() -> None:
    text = "employer_name,wages,ss_tax\nA,100,6.20\nB,100,\nC,100,0\n"
    records, errors = import_csv(text, "W2")
    assert errors == []
    boxes = [r.social_security_tax for r in records if isinstance(r, W2Data)]
    assert boxes == [Decimal("6.20"), None, Decimal("0")]
    assert "ss_tax" in (PAGES / "import_csv.html").read_text()


def test_new_inputs_are_in_the_reference_catalog() -> None:
    refs = known_input_refs()
    for name in (
        "ss_withheld_primary",
        "ss_withheld_spouse",
        "ss_withheld_largest_primary",
        "ss_withheld_largest_spouse",
        "wages_missing_box_4",
        "wages_missing_box_6",
    ):
        assert f"input.w2.{name}" in refs


def test_known_limit_texts_are_updated() -> None:
    page = (PAGES / "calculate.html").read_text()
    roadmap = Path("ROADMAP.md").read_text()
    assert "Part II-B (three or more children) is not computed" not in page
    assert "- Schedule 8812 Part II-B (three or more children).\n" not in roadmap
    for text in (page, roadmap):
        assert "Form 4137" in text and "codes A, B, M and N" in text
        assert "hand-entered" in text and "boxes 3 and 5" in text
    assert "also refigure Schedule 8812 Part II-B" in page
    assert "also lowers Schedule 8812 line 25" in roadmap
    for year in YEARS:
        rule = PACKS[year].rules[f"fed.{year}.credits.actc.phase_in"]
        assert "unmodeled" not in rule["description"]
