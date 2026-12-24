# SPDX-License-Identifier: AGPL-3.0-or-later
# Tax_Co-Pilot - Local-first personal tax software system
# Copyright (C) 2026  Tax_Co-Pilot Contributors
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""Schedule SE is one form per person; a claimable filer has no dependents.

Schedule SE (Form 1040) line 8a: "Total social security wages and tips (total
of boxes 3 and 7 on Form(s) W-2)"; line 4c: the $400 floor. Pub. 501, Dependent
Taxpayer Test, and IRC 152(b)(1). All people and amounts are made up.
"""

from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pytest
from starlette.datastructures import FormData

from app.engine.calculator import CalculationEngine
from app.engine.scenario_checks import UnsupportedScenarioError, result_notices
from app.engine.whatif import WhatIfEngine
from app.models.domain import Form1099NECData, StudentStatus, W2Data
from app.route_helpers.form_parsing import parse_tax_input_from_form
from app.services.csv_import import import_csv
from tests.test_historical_federal import PACKS, make, values

YEARS = [2021, 2022, 2023, 2024, 2025]
WAGE_BASE = {2021: 142800, 2022: 147000, 2023: 160200, 2024: 168600, 2025: 176100}
PAGES = Path("app/templates/pages")


def _nec(amount: int) -> list[Form1099NECData]:
    return [Form1099NECData(nonemployee_compensation=Decimal(amount))]


def _w2(box1: int, box3: int | None = None, box7: int | None = None) -> list[W2Data]:
    return [
        W2Data(
            wages=Decimal(box1),
            social_security_wages=None if box3 is None else Decimal(box3),
            tips=None if box7 is None else Decimal(box7),
        )
    ]


def _schedule_se(year: int, nec: int, ss_wages: int) -> Decimal:
    """Schedule SE lines 4a to 12 for one person, worked apart from the packs."""
    cent, dollar = Decimal("0.01"), Decimal(1)
    line_6 = (Decimal(nec) * Decimal("0.9235")).quantize(cent, ROUND_HALF_UP)
    if line_6 < 400:
        return Decimal(0)
    line_9 = max(Decimal(WAGE_BASE[year] - ss_wages), Decimal(0))
    line_10 = (min(line_6, line_9) * Decimal("0.124")).quantize(cent, ROUND_HALF_UP)
    line_11 = (line_6 * Decimal("0.029")).quantize(cent, ROUND_HALF_UP)
    return (line_10 + line_11).quantize(dollar, ROUND_HALF_UP)


# (primary NEC, Box 1, Box 3), (spouse NEC, Box 1, Box 3)
COUPLES = [
    ((0, 176100, 176100), (50000, 0, 0)),
    ((50000, 0, 0), (0, 176100, 176100)),
    ((150000, 0, 0), (150000, 0, 0)),
    ((300, 0, 0), (300, 0, 0)),
    ((300, 0, 0), (50000, 0, 0)),
    ((60000, 90000, 100000), (20000, 150000, 165000)),
]


@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("couple", COUPLES)
def test_each_spouse_has_a_schedule_se(year: int, couple: Any) -> None:
    first, second = couple
    people = [
        {"form_1099_necs": _nec(nec), "w2s": _w2(box1, box3)} for nec, box1, box3 in couple
    ]
    got = values(make(year, "mfj", primary=people[0], spouse=people[1]))
    taxes = [_schedule_se(year, nec, box3) for nec, _, box3 in (first, second)]
    halves = [(tax / 2).quantize(Decimal(1), ROUND_HALF_UP) for tax in taxes]
    assert got["se.total"] == sum(taxes)
    assert got["se.deduction"] == got["adjustments.se_tax"] == sum(halves)


# The three 2025 cases from the independent review, Social Security part only.
@pytest.mark.parametrize(
    ("status", "primary", "spouse", "expected"),
    [
        ("mfj", {"w2s": _w2(176100, 176100)}, {"form_1099_necs": _nec(50000)}, "5725.70"),
        ("mfj", {"form_1099_necs": _nec(150000)}, {"form_1099_necs": _nec(150000)}, "34354.20"),
        ("single", {"w2s": _w2(156500, 180000), "form_1099_necs": _nec(30000)}, None, "0"),
    ],
)
def test_reviewed_2025_cases(status: str, primary: Any, spouse: Any, expected: str) -> None:
    got = values(make(2025, status, primary=primary, spouse=spouse))
    assert got["se.primary_ss_tax"] + got["se.spouse_ss_tax"] == Decimal(expected)


@pytest.mark.parametrize(
    ("w2s", "ss_wages"),
    [
        (_w2(100000, 120000), 120000),
        (_w2(100000, 90000, 15000), 105000),  # box 7 adds to box 3
        (_w2(100000, 0), 0),  # a job outside Social Security: box 3 is really zero
        (_w2(100000), 100000),  # blank: box 1 stands in
        (_w2(100000) + _w2(20000, 30000), 130000),
    ],
)
def test_boxes_3_and_7_reduce_the_wage_base(w2s: list[W2Data], ss_wages: int) -> None:
    got = values(make(2024, "single", primary={"w2s": w2s, "form_1099_necs": _nec(100000)}))
    assert got["se.total"] == _schedule_se(2024, 100000, ss_wages)


# Form 8959 is one form for a couple: the spouses' Schedule SE lines 6 are added,
# and a spouse under the $400 floor adds nothing.
def test_additional_medicare_tax_adds_both_spouses() -> None:
    both = {"form_1099_necs": _nec(200000)}
    got = values(make(2024, "mfj", primary=both, spouse=both))
    assert got["se.net_earnings"] == 369400
    assert got["addl_medicare.final"] == 1075  # (369,400 - 250,000) x 0.9%
    small = {"form_1099_necs": _nec(300)}
    got = values(make(2024, "mfj", primary=both, spouse=small))
    assert got["se.net_earnings"] == 184700


def test_what_if_separate_returns_keep_the_spouse_schedule_se() -> None:
    joint = make(
        2024, "mfj", 60000, spouse={"form_1099_necs": _nec(50000)}, state_of_residence="GA"
    )
    result = WhatIfEngine(PACKS[2024]).compare_filing_status(joint)
    alone = values(make(2024, "mfs", primary={"form_1099_necs": _nec(50000)}))
    wages = values(make(2024, "mfs", 60000))
    assert result.scenario_b.refund_or_owed == alone["refund_or_owed"] + wages["refund_or_owed"]


# ─── Entering boxes 3 and 7 ──────────────────────────────────


def _form(**fields: str) -> FormData:
    base = {"tax_year": "2024", "filing_status": "mfj", "p_first": "A", "p_last": "B"}
    return FormData({**base, **fields})


def test_form_tells_blank_from_zero() -> None:
    inputs = parse_tax_input_from_form(
        _form(
            p_w2_0_wages="100",
            p_w2_1_wages="100",
            p_w2_1_ss_wages="0",
            s_first="C",
            s_w2_0_wages="100",
            s_w2_0_ss_wages="90",
            s_w2_0_ss_tips="20",
        ),
        YEARS,
    )
    blank, zero = inputs.taxpayers[0].w2s
    assert blank.social_security_wages is None and blank.tips is None
    assert zero.social_security_wages == 0
    spouse = inputs.taxpayers[1].w2s[0]
    assert spouse.social_security_wages == 90
    assert spouse.tips == 20


def test_a_w2_row_with_only_box_3_is_kept() -> None:
    inputs = parse_tax_input_from_form(_form(p_w2_0_ss_wages="5000"), YEARS)
    assert inputs.taxpayers[0].w2s[0].social_security_wages == 5000


@pytest.mark.parametrize(
    "path",
    [PAGES / "calculate.html", PAGES / "whatif.html", Path("app/static/js/forms.js")],
)
def test_every_w2_row_has_the_fields(path: Path) -> None:
    text = path.read_text()
    assert text.count("_ss_wages\"") == text.count("_medicare_wages\"") > 0
    assert text.count("_ss_tips\"") == text.count("_medicare_wages\"")


def test_csv_import_reads_boxes_3_and_7() -> None:
    text = "employer_name,wages,ss_wages,ss_tips\nA,100,120,5\nB,100,,\n"
    records, errors = import_csv(text, "W2")
    assert errors == []
    boxes = [(r.social_security_wages, r.tips) for r in records if isinstance(r, W2Data)]
    assert boxes == [(Decimal(120), Decimal(5)), (None, None)]


def test_notice_when_box_1_stands_in() -> None:
    def notices(**primary: Any) -> str:
        return " ".join(result_notices(make(2024, "mfj", primary=primary)))

    assert "Box 3" in notices(w2s=_w2(1000), form_1099_necs=_nec(1000))
    assert "Box 3" not in notices(w2s=_w2(1000, 1000), form_1099_necs=_nec(1000))
    assert "Box 3" not in notices(w2s=_w2(1000))
    # The other spouse's W-2 has nothing to do with this Schedule SE.
    split = make(2024, "mfj", 1000, spouse={"form_1099_necs": _nec(1000)})
    assert "Box 3" not in " ".join(result_notices(split))


# ─── A filer who can be claimed has no dependents ────────────


@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("status", ["single", "hoh", "mfj"])
@pytest.mark.parametrize("field", ["qualifying_children", "other_dependents"])
@pytest.mark.parametrize("unclaimed", [False, True])
def test_claimable_filer_cannot_claim_dependents(
    year: int, status: str, field: str, unclaimed: bool
) -> None:
    fields: dict[str, Any] = {field: 1}
    with pytest.raises(UnsupportedScenarioError, match="cannot claim dependents"):
        values(
            make(
                year,
                status,
                30000,
                can_be_claimed_as_dependent=True,
                dependency_not_claimed=unclaimed,
                **fields,
            )
        )


@pytest.mark.parametrize("year", YEARS)
def test_claimable_filer_keeps_the_eic_child(year: int) -> None:
    got = values(make(year, "hoh", 15000, can_be_claimed_as_dependent=True, eic_only_children=1))
    assert got["credits.eic.final"] > 0
    assert got["credits.ctc.final"] == got["credits.actc.final"] == 0


def test_message_gives_the_non_filer_exception_only_from_2022() -> None:
    def message(year: int) -> str:
        with pytest.raises(UnsupportedScenarioError) as error:
            values(make(year, "single", 1, can_be_claimed_as_dependent=True, other_dependents=1))
        return str(error.value)

    assert "not required to file" in message(2022)
    assert "not required to file" not in message(2021)


def test_care_credit_notice_for_a_claimable_filer() -> None:
    care: dict[str, Any] = {
        "dependent_care_expenses": Decimal(1000),
        "dependent_care_qualifying_persons": 1,
    }
    claimable = make(2024, "single", 30000, can_be_claimed_as_dependent=True, **care)
    assert any("under 13" in text for text in result_notices(claimable))
    assert not any("under 13" in text for text in result_notices(make(2024, "single", 1, **care)))


def test_closed_gaps_are_no_longer_listed() -> None:
    for path in (PAGES / "calculate.html", Path("ROADMAP.md")):
        text = path.read_text()
        assert "whole household, not boxes 3 and 7" not in text
        assert "household W-2 Box 1 wages" not in text
        assert "Child credits are still calculated" not in text
        assert "still gets child credits" not in text


# Pub. 501, Joint Return Test (IRC 152(b)(2)): joint filers can be claimed only
# when they file just to get back withheld or estimated tax.
JOINT_SENTENCE = (
    "If you file jointly for any reason other than only getting back withheld or "
    "estimated tax, nobody can claim either of you, so clear the box and keep the dependents"
)
EXCEPTION = (
    " If that person is not required to file and either does not file or files only "
    "to get back withheld or estimated tax, clear the box instead."
)
NOT_JOINT = (
    "You ticked 'Someone can claim me as a dependent', so you cannot claim dependents "
    "(on a joint return, neither of you can): enter 0 for Qualifying Children and "
    "Other Dependents. A child who counts for the earned income credit goes in the "
    "EIC children field."
)


def _refusal(year: int, status: str, **fields: Any) -> str:
    with pytest.raises(UnsupportedScenarioError) as error:
        values(make(year, status, 30000, can_be_claimed_as_dependent=True, **fields))
    return str(error.value)


@pytest.mark.parametrize("year", YEARS)
def test_joint_refusal_first_says_to_clear_the_box(year: int) -> None:
    message = _refusal(year, "mfj", qualifying_children=1)
    assert message.startswith(
        "You ticked 'Someone can claim me as a dependent' on a joint return. "
        f"{JOINT_SENTENCE} (Pub. 501, Joint Return Test)."
    )
    assert "enter 0 for Qualifying Children and Other Dependents." in message
    # A joint return that claims the credit is not one filed only for a refund.
    assert "EIC children" not in message
    assert message.endswith(EXCEPTION) is (year > 2021)


@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize(
    ("status", "fields"),
    [
        ("single", {"other_dependents": 1}),
        ("mfs", {"qualifying_children": 1}),
        ("qss", {"qualifying_children": 1}),
        ("hoh", {"qualifying_children": 1}),
        ("hoh", {"other_dependents": 1, "eic_only_children": 1}),
    ],
)
def test_other_refusals_are_unchanged(year: int, status: str, fields: dict[str, Any]) -> None:
    assert _refusal(year, status, **fields) == NOT_JOINT + (EXCEPTION if year > 2021 else "")


# Pub. 501, Table 4: a relative who is not a qualifying child makes a head of
# household only if the filer can claim them.
@pytest.mark.parametrize("year", YEARS)
def test_refusal_warns_about_head_of_household(year: int) -> None:
    message = _refusal(year, "hoh", other_dependents=1)
    assert message.startswith(NOT_JOINT)
    assert message.endswith(
        " If the box stays ticked, a parent or other relative who is not your qualifying "
        "child does not make you head of household (Pub. 501, Table 4): without a "
        "qualifying child, choose another filing status."
    )


def test_claimed_dependent_hint_covers_the_joint_return() -> None:
    text = (PAGES / "calculate.html").read_text()
    hint = text.split('name="claimed_dependent"')[1].split("</div>")[0]
    assert f"Joint return. {JOINT_SENTENCE} (Pub. 501, Joint Return Test)." in hint
    assert "When the box is right, you cannot claim dependents" in hint


# Form 2441 instructions, Qualifying Person(s), item 3: a disabled person still
# counts when the only bar to claiming them is that the filer can be claimed.
# The packs give no care credit to such a filer, so the texts must say so.
@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("unclaimed", [False, True])
def test_claimable_filer_gets_no_care_credit_and_is_told(year: int, unclaimed: bool) -> None:
    inputs = make(
        year,
        "single",
        60000,
        can_be_claimed_as_dependent=True,
        dependency_not_claimed=unclaimed,
        dependent_care_expenses=Decimal(3000),
        dependent_care_qualifying_persons=1,
    )
    assert values(inputs)["credits.care.final"] == 0
    (notice,) = [n for n in result_notices(inputs) if n.startswith("Dependent care credit")]
    for part in (
        "the app gives none to a filer who can be claimed",
        "child under 13",
        "disabled qualifying person can still count",
        "lived apart for the last 6 months",
        "Form 2441 instructions, Qualifying Person(s), item 3",
        "by hand",
        "can be too low",
    ):
        assert part in notice, part


@pytest.mark.parametrize("path", [PAGES / "calculate.html", Path("ROADMAP.md")])
def test_listed_care_limit_says_no_credit_is_given(path: Path) -> None:
    (line,) = [
        x
        for x in path.read_text().splitlines()
        if "Dependent care credit" in x and ("can be claimed" in x or "can claim you" in x)
    ]
    for part in (
        "child under 13",
        "lived apart for the last 6 months",
        "disabled qualifying person",
        "item 3",
        "by hand",
        "too low",
    ):
        assert part in line, part
    assert "none is given" in line or "the app gives none" in line


# Form 2441 instructions, special rule for children of divorced or separated
# parents or parents who live apart (IRC 21(e)(5)): the custodial parent's child
# can count although the parent cannot claim them. The packs still give nothing.
def test_care_notice_names_parents_living_apart() -> None:
    primary = {
        "age_at_year_end": 22,
        "student_status": StudentStatus.FULL_TIME,
        "w2s": [W2Data(wages=Decimal(30000), federal_withheld=Decimal(1500))],
    }
    inputs = make(
        2024,
        "hoh",
        primary=primary,
        can_be_claimed_as_dependent=True,
        eic_only_children=1,
        dependent_care_expenses=Decimal(3000),
        dependent_care_qualifying_persons=1,
    )
    run = CalculationEngine(PACKS[2024], inputs).run()
    assert run.output.dependent_care_credit == 0
    assert run.output.refund_or_owed == 3733
    (notice,) = [n for n in result_notices(inputs) if n.startswith("Dependent care credit")]
    assert "lived apart for the last 6 months of the year" in notice
    assert "the parent the child lived with for more nights" in notice
    assert "That is right for a child under 13" not in notice


OLDER_CARE_NOTICE = (
    "Dependent care credit: self-employment income is not reduced here by the deductible "
    "part of self-employment tax (Form 2441), so the credit can be too high when that "
    "income is below the expense limit. Check it by hand."
)


@pytest.mark.parametrize("claimable", [True, False])
def test_care_notices_do_not_clash(claimable: bool) -> None:
    inputs = make(
        2024,
        "single",
        5000,
        primary={"w2s": _w2(5000, 5000), "form_1099_necs": _nec(2000)},
        can_be_claimed_as_dependent=claimable,
        dependent_care_expenses=Decimal(3000),
        dependent_care_qualifying_persons=1,
    )
    care = [n for n in result_notices(inputs) if n.startswith("Dependent care credit")]
    if claimable:
        (notice,) = care
        assert "the app gives none" in notice
        assert "can be too high" not in notice
    else:
        assert care == [OLDER_CARE_NOTICE]
