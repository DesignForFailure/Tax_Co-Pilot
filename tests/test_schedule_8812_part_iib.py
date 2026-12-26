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

from app.engine.calculator import known_input_refs
from app.engine.scenario_checks import UnsupportedScenarioError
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
        "wages_missing_payroll_tax",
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
